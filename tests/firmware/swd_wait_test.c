#include "swd_wait.h"
#include <assert.h>
#include <stdio.h>

/** AI:模拟一笔持续收到 WAIT 的访问，线上时间和探针额外延时分别计入。
 * @param wait 同包共用状态。@param limit 主机允许的重试次数。@param wire_us 一次尝试的线路耗时。
 * @param busy_us 从首个 WAIT 起目标忙时长。@return 读到成功应答时的经过时间，重试用尽返回 UINT32_MAX。
 */
static uint32_t simulate(swd_wait_t *wait, uint32_t limit, uint32_t wire_us, uint32_t busy_us)
{
    const uint32_t start = UINT32_MAX - 2000U; /* AI:覆盖微秒计时器回绕。 */
    uint32_t elapsed = 0;
    for (uint32_t n = 1; n <= limit; ++n) {
        uint32_t delay = swd_wait_delay(wait, limit, n, start + elapsed);
        assert(n > 2 || delay == 0);
        assert(delay <= 3200);
        elapsed += delay + wire_us;
        if (elapsed >= busy_us) return elapsed;
    }
    return UINT32_MAX;
}

/** AI:验证不同上位机配置、短忙、永久忙及一包多笔的等待边界。@return 全部断言通过时返回 0。 */
int main(void)
{
    const uint32_t busy[] = {3, 40, 90, 100};
    const uint32_t costs[] = {0, 1, 13, 65, 130};
    for (unsigned limit = 64; limit <= 150; ++limit) {
        for (unsigned c = 0; c < sizeof(costs) / sizeof(costs[0]); ++c) {
            for (unsigned i = 0; i < sizeof(busy) / sizeof(busy[0]); ++i) {
                swd_wait_t wait = {.remaining_us = SWD_WAIT_BUDGET_US};
                uint32_t ready = busy[i] * 1000U;
                uint32_t elapsed = simulate(&wait, limit, costs[c], ready);
                assert(elapsed >= ready && elapsed <= ready + 3200U + costs[c]);
            }
            swd_wait_t wait = {.remaining_us = SWD_WAIT_BUDGET_US};
            assert(simulate(&wait, limit, costs[c], 110000) == UINT32_MAX);
        }
    }

    swd_wait_t packet = {.remaining_us = SWD_WAIT_BUDGET_US};
    assert(simulate(&packet, 0, 0, 1) == UINT32_MAX);
    assert(simulate(&packet, 2, 1, 2) == 2);
    assert(packet.remaining_us == 100000);
    assert(simulate(&packet, 100, 0, 60000) != UINT32_MAX);
    assert(simulate(&packet, 100, 0, 60000) == UINT32_MAX);
    assert(packet.remaining_us == 0);
    assert(simulate(&packet, 100, 2, 100) == 100);

    swd_wait_t next = {.remaining_us = SWD_WAIT_BUDGET_US};
    assert(simulate(&next, UINT16_MAX, 0, UINT32_MAX) == UINT32_MAX);
    assert(next.remaining_us == 0);
    puts("SWD WAIT scheduling, retry limits, timer wrap and shared packet budget passed");
    return 0;
}
