#include <stdio.h>
#include "DAP_config.h"
#include "packet.h"
#include "swd_wait.h"
#include "esp_mac.h"
#include "esp_rom_sys.h"
#include "tinyusb.h"
#include "tinyusb_default_config.h"
#include "tusb.h"

char probe_serial[13];
static const char *strings[] = {"\x09\x04", DAP_VENDOR, DAP_PRODUCT, probe_serial, "CMSIS-DAP v2"};

/* AI:实验使用乐鑫 TinyUSB 单 Vendor 接口默认 VID/PID，不用于正式产品分发。 */
static const tusb_desc_device_t device = {
    .bLength = sizeof(tusb_desc_device_t),
    .bDescriptorType = TUSB_DESC_DEVICE,
    .bcdUSB = 0x0210,
    .bMaxPacketSize0 = CFG_TUD_ENDPOINT0_SIZE,
    .idVendor = TINYUSB_ESPRESSIF_VID,
    .idProduct = 0x4020,
    .bcdDevice = 0x0101,
    .iManufacturer = 1,
    .iProduct = 2,
    .iSerialNumber = 3,
    .bNumConfigurations = 1,
};

static const uint8_t config[] = {
    TUD_CONFIG_DESCRIPTOR(1, 1, 0, TUD_CONFIG_DESC_LEN + TUD_VENDOR_DESC_LEN, 0, 100),
    TUD_VENDOR_DESCRIPTOR(0, 4, 0x01, 0x81, DAP_PACKET_SIZE),
};

/* AI:单接口设备在设备级声明 WinUSB 和 Arm 接口 GUID，不使用复合设备的配置与功能子集。 */
#define MS_OS_REQUEST 0x20
static const struct __attribute__((packed)) {
    uint8_t header[10], compatible_id[20], property[8];
    uint16_t name[21], data_length, guid[40];
} ms_os = {
    .header = {10, 0, 0, 0, U32_TO_U8S_LE(0x06030000), U16_TO_U8S_LE(sizeof(ms_os))},
    .compatible_id = {20, 0, 3, 0, 'W', 'I', 'N', 'U', 'S', 'B'},
    .property = {U16_TO_U8S_LE(sizeof(ms_os) - 30), 4, 0, 7, 0, sizeof(ms_os.name), 0},
    .name = u"DeviceInterfaceGUIDs",
    .data_length = sizeof(ms_os.guid),
    .guid = u"{CDB3B5AD-293B-4663-AA36-1AAE46463776}\0",
};

static const uint8_t bos[] = {
    TUD_BOS_DESCRIPTOR(TUD_BOS_DESC_LEN + TUD_BOS_MICROSOFT_OS_DESC_LEN, 1),
    TUD_BOS_MS_OS_20_DESCRIPTOR(sizeof(ms_os), MS_OS_REQUEST),
};

/** AI:告知主机如何读取 WinUSB 描述符。@return 持续有效的 BOS 描述符。 */
const uint8_t *tud_descriptor_bos_cb(void)
{
    return bos;
}

/** AI:只响应本探针声明的微软描述符请求。
 * @param rhport USB 端口。@param stage 控制传输阶段。@param request 主机请求。
 * @return 请求已处理返回真，否则拒绝。
 */
bool tud_vendor_control_xfer_cb(uint8_t rhport, uint8_t stage, const tusb_control_request_t *request)
{
    if (request->bmRequestType != 0xC0 || request->bRequest != MS_OS_REQUEST ||
        request->wIndex != 7 || request->wValue != 0) return false;
    return stage != CONTROL_STAGE_SETUP ||
           tud_control_xfer(rhport, request, (void *)&ms_os, sizeof(ms_os));
}

/* AI:探针按单包串行执行，组合命令中的子命令共用额度。 */
static swd_wait_t packet_wait;

/** AI:仅在 Arm 协议栈允许再次尝试 WAIT 时延时。@param attempt 重试序号，从 1 开始。@return 无。 */
void probe_wait_interval(uint32_t attempt)
{
    if (DAP_TransferAbort || !packet_wait.remaining_us) return;
    uint32_t delay = swd_wait_delay(&packet_wait, DAP_Data.transfer.retry_count, attempt, TIMESTAMP_GET());
    if (delay) esp_rom_delay_us(delay);
}

/** AI:在 TinyUSB 任务中顺序处理单包 DAP 请求。
 * @param idx 接口序号。@param buffer 请求包。@param size 实际接收长度。@return 无。
 */
void tud_vendor_rx_cb(uint8_t idx, const uint8_t *buffer, uint16_t size)
{
    uint8_t response[DAP_PACKET_SIZE] = {ID_DAP_Invalid};
    if (idx != 0 || size == 0 || size > DAP_PACKET_SIZE) return;
    uint16_t length = 1;
    if (packet_fits(buffer, size)) {
        packet_wait.remaining_us = SWD_WAIT_BUDGET_US;
        length = (uint16_t)DAP_ExecuteCommand(buffer, response);
    }
    if (tud_vendor_write(response, length) != length) DAP_Setup();
}

/** AI:USB 配置发生变化时清除上次会话并释放目标引脚。
 * @param event USB 连接事件。@param arg 未使用。@return 无。
 */
static void usb_event(tinyusb_event_t *event, void *arg)
{
    if (event->id == TINYUSB_EVENT_DETACHED || event->id == TINYUSB_EVENT_ATTACHED) DAP_Setup();
}

/** AI:在 USB 任务所在的 CPU 核分配专用 GPIO，切换矩阵期间锁住输入态，避免误驱动。@return 无。 */
static void init_swd_pins(void)
{
    const gpio_config_t inputs = {
        .pin_bit_mask = (1ULL << DAP_IO) | (1ULL << DAP_CLK) | (1ULL << DAP_RST),
        .mode = GPIO_MODE_INPUT,
    };
    ESP_ERROR_CHECK(gpio_config(&inputs));
    const int pins[] = {DAP_IO, DAP_CLK};
    const dedic_gpio_bundle_config_t config = {
        .gpio_array = pins,
        .array_size = 2,
        .flags = {.in_en = 1, .out_en = 1},
    };
    dedic_gpio_bundle_handle_t bundle;
    ESP_ERROR_CHECK(gpio_hold_en(DAP_IO));
    ESP_ERROR_CHECK(gpio_hold_en(DAP_CLK));
    ESP_ERROR_CHECK(dedic_gpio_new_bundle(&config, &bundle));
    uint32_t in_mask, out_mask;
    ESP_ERROR_CHECK(dedic_gpio_get_in_mask(bundle, &in_mask));
    ESP_ERROR_CHECK(dedic_gpio_get_out_mask(bundle, &out_mask));
    if (in_mask != (DAP_DATA_MASK | DAP_CLOCK_MASK) || out_mask != in_mask) {
        ESP_ERROR_CHECK(ESP_ERR_INVALID_STATE);
    }
    PORT_OFF();
    /* AI:输入输出换向仍使用 GPIO_ENABLE，数据和时钟值由专用指令控制。 */
    gpio_ll_set_output_enable_ctrl(&GPIO, DAP_IO, false, false);
    gpio_ll_set_output_enable_ctrl(&GPIO, DAP_CLK, false, false);
    ESP_ERROR_CHECK(gpio_hold_dis(DAP_IO));
    ESP_ERROR_CHECK(gpio_hold_dis(DAP_CLK));
}

/** AI:启动独立 USB 探针，不运行工具板的按键、供电、网络或采集任务。@return 无。 */
void app_main(void)
{
    init_swd_pins();
    DAP_Setup();
    uint8_t mac[6];
    ESP_ERROR_CHECK(esp_efuse_mac_get_default(mac));
    snprintf(probe_serial, sizeof(probe_serial), "%02X%02X%02X%02X%02X%02X", MAC2STR(mac));

    tinyusb_config_t usb = TINYUSB_DEFAULT_CONFIG(usb_event);
    usb.task.xCoreID = xPortGetCoreID();
    usb.descriptor.device = &device;
    usb.descriptor.full_speed_config = config;
    usb.descriptor.string = strings;
    usb.descriptor.string_count = sizeof(strings) / sizeof(strings[0]);
    ESP_ERROR_CHECK(tinyusb_driver_install(&usb));
}
