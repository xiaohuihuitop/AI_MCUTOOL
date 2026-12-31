#include <stdint.h>
#include "SEGGER_RTT.h"

extern uint32_t _stack_top, _data_load, _data_start, _data_end, _bss_start, _bss_end;

/** AI:应用入口，初始化 RAM 后开始记录。@return 不返回。 */
void Reset_Handler(void);

/** AI:调试时在此检查异常现场。@return 不返回。 */
static void fault(void)
{
    for (;;) {}
}

/* AI:本示例不使能中断，SysTick 仅作轮询计时。 */
__attribute__((section(".vectors"), used))
static const uintptr_t vectors[] = {
    (uintptr_t)&_stack_top, (uintptr_t)Reset_Handler, (uintptr_t)fault, (uintptr_t)fault,
    [15] = (uintptr_t)fault,
};

volatile uint32_t counter; /**< AI:每次准备发送日志时递增，用于按名称和地址回读。 */
volatile uint32_t skipped; /**< AI:上行缓冲区满时整条跳过的消息数。 */

/** AI:将计数值编码为 8 位十六进制，写入非阻塞 RTT 上行通道 0。
 * @param value 本次计数值。@return 无。
 */
static void send_count(uint32_t value)
{
    char line[] = "PY32 0x00000000\n";
    for (unsigned i = 0; i < 8; ++i) {
        line[14 - i] = "0123456789ABCDEF"[value & 15U];
        value >>= 4;
    }
    if (SEGGER_RTT_Write(0, line, sizeof(line) - 1U) != sizeof(line) - 1U) ++skipped;
}

void Reset_Handler(void)
{
    uint32_t *src = &_data_load;
    for (uint32_t *p = &_data_start; p < &_data_end; ++p) *p = *src++;
    for (uint32_t *p = &_bss_start; p < &_bss_end; ++p) *p = 0;
    SEGGER_RTT_Init();

    /* AI:沿用 PY32F030x8 复位后的 HSI 和未分频 AHB。按普冉 SystemCoreClockUpdate 的频率表计时。 */
    static const uint32_t hsi_hz[] = {4000000U, 8000000U, 16000000U, 22120000U, 24000000U};
    const volatile uint32_t *const rcc = (const volatile uint32_t *)0x40021000UL;
    uint32_t index = (rcc[1] >> 13) & 7U;
    if (index >= sizeof(hsi_hz) / sizeof(hsi_hz[0])) fault();
    uint32_t hclk = hsi_hz[index] >> ((rcc[0] >> 11) & 7U);
    volatile uint32_t *const systick = (uint32_t *)0xE000E010UL;
    systick[1] = hclk / 10U - 1U;
    systick[2] = 0;
    systick[0] = 5;
    for (;;) {
        if (systick[0] & (1U << 16)) send_count(++counter);
    }
}
