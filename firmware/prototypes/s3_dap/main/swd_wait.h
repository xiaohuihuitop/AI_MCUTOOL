#pragma once

#include <stdint.h>

#define SWD_WAIT_BUDGET_US 100000U /**< AI:一个 USB 请求包最多主动延时 100 ms。 */
#define SWD_WAIT_FAST_RETRIES 2U    /**< AI:短暂总线忙先立即重试。 */
#define SWD_WAIT_MIN_SLOTS 64U      /**< AI:按 OpenOCD 的次数限制单次间隔，少量重试不强行等满。 */
#define SWD_WAIT_MAX_SLOTS 150U     /**< AI:按 pyOCD 的次数限制调度跨度，更多重试仍由主机控制。 */

typedef struct {
    uint32_t first_us;      /**< AI:当前连续 WAIT 的起点。 */
    uint32_t remaining_us;  /**< AI:同包不同传输共享剩余主动延时。 */
} swd_wait_t;

/** AI:按连续忙的实际经过时间安排下一次 SWD 重试，扣除本包延时额度。
 * @param wait 当前 USB 包的等待状态。@param retries 主机为单笔传输配置的重试上限。
 * @param attempt 即将进行的重试序号，从 1 开始。@param now_us 微秒计时器低 32 位。
 * @return 还需主动等待的微秒数，0 表示立即重试。重试及终止判断由 Arm 协议栈负责。
 */
static inline uint32_t swd_wait_delay(swd_wait_t *wait, uint32_t retries,
                                      uint32_t attempt, uint32_t now_us)
{
    if (attempt == 1U) wait->first_us = now_us;
    if (attempt <= SWD_WAIT_FAST_RETRIES || attempt > retries ||
        attempt > SWD_WAIT_MAX_SLOTS || !wait->remaining_us) return 0;

    uint32_t slots = retries;
    if (slots < SWD_WAIT_MIN_SLOTS) slots = SWD_WAIT_MIN_SLOTS;
    if (slots > SWD_WAIT_MAX_SLOTS) slots = SWD_WAIT_MAX_SLOTS;
    slots -= SWD_WAIT_FAST_RETRIES;
    uint32_t index = attempt - SWD_WAIT_FAST_RETRIES;

    /* AI:按平方分布重试时刻，短忙密集、长忙稀疏。线上传输本身耗去的时间无需再等。 */
    uint32_t due = SWD_WAIT_BUDGET_US * index * index / (slots * slots);
    uint32_t elapsed = now_us - wait->first_us;
    if (elapsed >= due) return 0;
    uint32_t delay = due - elapsed;
    if (delay > wait->remaining_us) delay = wait->remaining_us;
    wait->remaining_us -= delay;
    return delay;
}
