#pragma once

#include "esp_attr.h"

/* AI:只在 SW_DP.c 中取代 Arm 的高速传输函数。S3 硬件循环的每个半周期安排 9 条指令。
 * 数据和时钟分别占专用通道 0 和 1，其余通道不变。 */
_Static_assert(CONFIG_ESP_DEFAULT_CPU_FREQ_MHZ == 240 && DAP_DATA_MASK == 1 && DAP_CLOCK_MASK == 2,
               "Fast SWD requires 240 MHz and dedicated GPIO channels 0/1");

/** AI:从最低位起发送，在下降沿同时更新 SWDIO，超过一字的部分发送低电平。
 * @param bits 要发送的值。@param count 连续时钟数，必须为正。@return 无。
 */
__STATIC_FORCEINLINE void fast_out(uint32_t bits, uint32_t count)
{
    uint32_t bit;
    __asm__ volatile (
        "loop %[count], 1f\n"
        "extui %[bit], %[bits], 0, 1\n"
        "ee.wr_mask_gpio_out %[bit], %[both]\n"
        "srli %[bits], %[bits], 1\n"
        ".rept 7\n nop.n\n .endr\n"
        "ee.wr_mask_gpio_out %[clk], %[clk]\n"
        ".rept 7\n nop.n\n .endr\n"
        "1:\n"
        : [bit] "=&r"(bit), [bits] "+&r"(bits)
        : [count] "r"(count), [both] "r"(DAP_DATA_MASK | DAP_CLOCK_MASK), [clk] "r"(DAP_CLOCK_MASK)
        : "memory");
}

/** AI:保持 SWDIO 为输入，在上升沿前采样并按低位在先拼接。
 * @param count 时钟数，必须为正。@return 最近 32 位输入，长度不足时右对齐。
 */
__STATIC_FORCEINLINE uint32_t fast_in(uint32_t count)
{
    uint32_t bits = 0, sample;
    __asm__ volatile (
        "loop %[count], 1f\n"
        "ee.wr_mask_gpio_out %[zero], %[clk]\n"
        ".rept 7\n nop.n\n .endr\n"
        "ee.get_gpio_in %[sample]\n"
        "ee.wr_mask_gpio_out %[clk], %[clk]\n"
        "slli %[sample], %[sample], 31\n"
        "srli %[bits], %[bits], 1\n"
        "or %[bits], %[bits], %[sample]\n"
        ".rept 5\n nop.n\n .endr\n"
        "1:\n"
        : [sample] "=&r"(sample), [bits] "+&r"(bits)
        : [count] "r"(count), [zero] "r"(0U), [clk] "r"(DAP_CLOCK_MASK)
        : "memory");
    return count < 32 ? bits >> (32 - count) : bits;
}

/** AI:做偶校验，避免在高速传输中调用 Flash 内的库函数。
 * @param value 参与校验的数据。@return 数据中 1 的数量为奇数时返回 1，否则返回 0。
 */
__STATIC_FORCEINLINE uint32_t fast_parity(uint32_t value)
{
    value ^= value >> 16;
    value ^= value >> 8;
    value ^= value >> 4;
    return (0x6996U >> (value & 15U)) & 1U;
}

/** AI:执行一次高速 SWD 访问，保留 Arm 的换向、时间戳及错误应答语义。
 * @param request Arm DAP 的端口、读写、地址与时间戳标志。@param data 写入数据或读取结果，空指针表示丢弃读值。
 * @return SWD 应答或读数据奇偶校验错误。WAIT 由上层按主机配置重试。
 */
static uint8_t IRAM_ATTR __attribute__((noinline)) SWD_TransferFast(uint32_t request, uint32_t *data)
{
    const uint32_t address = request & 15U;
    const bool read = request & DAP_TRANSFER_RnW;
    const uint32_t turn = DAP_Data.swd_conf.turnaround;
    /* AI:起始位、4 位请求、偶校验、停止位 0 和停驻位 1。 */
    fast_out(0x81U | (address << 1) | (fast_parity(address) << 5), 8);
    PIN_SWDIO_OUT_DISABLE();
    __asm__ volatile ("memw" ::: "memory");
    uint8_t ack = (uint8_t)(fast_in(turn + 3U) >> turn);
    if (ack == DAP_TRANSFER_OK) {
        if (read) {
            uint32_t value = fast_in(32);
            if ((fast_in(1 + turn) & 1U) != fast_parity(value)) ack = DAP_TRANSFER_ERROR;
            PIN_SWDIO_OUT_ENABLE();
            if (data) *data = value;
        } else {
            fast_in(turn);
            PIN_SWDIO_OUT_ENABLE();
            __asm__ volatile ("memw" ::: "memory");
            uint32_t value = *data;
            fast_out(value, 32);
            fast_out(fast_parity(value), 1);
        }
        if (request & DAP_TRANSFER_TIMESTAMP) DAP_Data.timestamp = TIMESTAMP_GET();
        uint32_t idle = DAP_Data.transfer.idle_cycles;
        fast_out(0, idle < SWD_FAST_IDLE_CLOCKS ? SWD_FAST_IDLE_CLOCKS : idle);
    } else {
        /* AI:无效应答时目标可能仍在发送数据，释放 33 位后才接管线路。 */
        bool invalid = ack != DAP_TRANSFER_WAIT && ack != DAP_TRANSFER_FAULT;
        bool phase = DAP_Data.swd_conf.data_phase;
        fast_in(turn + ((invalid || (phase && read)) ? 33U : 0U));
        PIN_SWDIO_OUT_ENABLE();
        if (!invalid && phase && !read) fast_out(0, 33);
    }
    PIN_SWDIO_TMS_SET();
    return ack;
}
