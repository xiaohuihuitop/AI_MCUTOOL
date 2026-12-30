#pragma once

#include <stdint.h>
#include <string.h>
#include "driver/dedic_gpio.h"
#include "driver/gpio.h"
#include "esp_cpu.h"
#include "esp_timer.h"
#include "hal/dedic_gpio_cpu_ll.h"
#include "hal/gpio_ll.h"
#include "soc/gpio_struct.h"

/* AI:仅适用于独立 S3 开发板。正式工具板的 4、5、6 已接按键驱动。 */
#define DAP_IO GPIO_NUM_4
#define DAP_CLK GPIO_NUM_5
#define DAP_RST GPIO_NUM_6
#define DAP_PRODUCT "MCU TOOL S3 CMSIS-DAP"
#define DAP_VENDOR "MCU TOOL"
extern char probe_serial[13]; /**< AI:原生 USB 与 DAP 共用芯片出厂地址生成的序列号。 */

#define DAP_SWD 1
#define DAP_JTAG 0
#define DAP_DEFAULT_PORT 1U
#define DAP_DEFAULT_SWJ_CLOCK 100000U /**< AI:初次飞线验证从 100 kHz 开始。 */
#define DAP_PACKET_SIZE 64U
#define DAP_PACKET_COUNT 1U /**< AI:每次只处理一个全速 USB 包。 */
#define SWO_UART 0
#define SWO_MANCHESTER 0
#define SWO_STREAM 0
#define DAP_UART 0
#define DAP_UART_USB_COM_PORT 0
#define TIMESTAMP_CLOCK 1000000U
#define TIMESTAMP_GET() ((uint32_t)esp_timer_get_time())
#define CPU_CLOCK (CONFIG_ESP_DEFAULT_CPU_FREQ_MHZ * 1000000U)
#define IO_PORT_WRITE_CYCLES 2U
#define DELAY_SLOW_CYCLES 1U
#define DELAY_FAST_CYCLES 6U /**< AI:240 MHz 下 Arm 在请求达到 15 MHz 时选择定长移位。 */
#define SWD_FAST_IDLE_CLOCKS 16U /**< AI:高速传输后保持数据线低并补时钟，给访问端口完成本次操作。 */
#define __WEAK __attribute__((weak))
#define __STATIC_FORCEINLINE static inline __attribute__((always_inline))

/** AI:为目标连续忙的 SWD 传输安排间隔。@param attempt 重试序号，从 1 开始。@return 无。 */
void probe_wait_interval(uint32_t attempt);

/** AI:按 CPU 周期等待，使用无符号差值跨越计数器回绕。@param cycles 需等待的周期数。@return 无。 */
__STATIC_FORCEINLINE void PIN_DELAY_SLOW(uint32_t cycles)
{
    uint32_t start = esp_cpu_get_cycle_count();
    while ((uint32_t)(esp_cpu_get_cycle_count() - start) < cycles) {}
}

/** AI:将探针信息连同结束符写入 DAP 响应。@param dst 响应区。@param text 固定短字符串。@return 实际写入字节数。 */
static inline uint8_t probe_string(char *dst, const char *text)
{
    size_t length = strlen(text) + 1;
    memcpy(dst, text, length);
    return (uint8_t)length;
}

#define DAP_GetVendorString(dst) probe_string(dst, DAP_VENDOR)
#define DAP_GetProductString(dst) probe_string(dst, DAP_PRODUCT)
#define DAP_GetSerNumString(dst) probe_string(dst, probe_serial)
#define DAP_GetProductFirmwareVersionString(dst) probe_string(dst, "0.1.0")
/* AI:这是通用外接探针，不假定当前目标板型号。 */
#define DAP_GetTargetDeviceVendorString(dst) 0U
#define DAP_GetTargetDeviceNameString(dst) 0U
#define DAP_GetTargetBoardVendorString(dst) 0U
#define DAP_GetTargetBoardNameString(dst) 0U

/** AI:关闭输出，保留专用 GPIO 路由及输入，以便下一次连接。@return 无。 */
static inline void PORT_OFF(void)
{
    gpio_ll_output_disable(&GPIO, DAP_IO);
    gpio_ll_output_disable(&GPIO, DAP_CLK);
    gpio_ll_output_disable(&GPIO, DAP_RST);
}

#define DAP_SETUP() PORT_OFF()
/* AI:数据为专用通道 0，时钟为通道 1。GPIO 写掩码只改变对应的一根线。 */
#define DAP_DATA_MASK 1U
#define DAP_CLOCK_MASK 2U
#define PIN_SWCLK_TCK_IN() ((dedic_gpio_cpu_ll_read_in() & DAP_CLOCK_MASK) >> 1)
#define PIN_SWCLK_TCK_SET() dedic_gpio_cpu_ll_write_mask(DAP_CLOCK_MASK, DAP_CLOCK_MASK)
#define PIN_SWCLK_TCK_CLR() dedic_gpio_cpu_ll_write_mask(DAP_CLOCK_MASK, 0)
#define PIN_SWDIO_IN() (dedic_gpio_cpu_ll_read_in() & DAP_DATA_MASK)
#define PIN_SWDIO_OUT(bit) dedic_gpio_cpu_ll_write_mask(DAP_DATA_MASK, (bit))
#define PIN_SWDIO_TMS_IN() PIN_SWDIO_IN()
#define PIN_SWDIO_TMS_SET() PIN_SWDIO_OUT(1)
#define PIN_SWDIO_TMS_CLR() PIN_SWDIO_OUT(0)
#define PIN_SWDIO_OUT_ENABLE() gpio_ll_output_enable(&GPIO, DAP_IO)
#define PIN_SWDIO_OUT_DISABLE() gpio_ll_output_disable(&GPIO, DAP_IO)
#define PIN_nRESET_IN() gpio_ll_get_level(&GPIO, DAP_RST)
#define PIN_nRESET_OUT(bit) gpio_ll_set_level(&GPIO, DAP_RST, (bit) & 1U)

/** AI:连接 SWD 时先预置空闲电平，再开放驱动。复位脚仅开漏拉低。@return 无。 */
static inline void PORT_SWD_SETUP(void)
{
    PIN_nRESET_OUT(1);
    ESP_ERROR_CHECK(gpio_set_direction(DAP_RST, GPIO_MODE_INPUT_OUTPUT_OD));
    PIN_SWCLK_TCK_SET();
    PIN_SWDIO_TMS_SET();
    gpio_ll_output_enable(&GPIO, DAP_CLK);
    PIN_SWDIO_OUT_ENABLE();
}

/* AI:复位交由调试软件用 SWJ_Pins 控制，不提供专用复位序列、JTAG 或指示灯。 */
#define RESET_TARGET() 0U
#define PIN_TDI_IN() 0U
#define PIN_TDI_OUT(bit) ((void)(bit))
#define PIN_TDO_IN() 0U
#define PIN_nTRST_IN() 0U
#define PIN_nTRST_OUT(bit) ((void)(bit))
#define LED_CONNECTED_OUT(bit) ((void)(bit))
#define LED_RUNNING_OUT(bit) ((void)(bit))
