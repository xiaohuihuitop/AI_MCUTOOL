#pragma once

#include <stdbool.h>
#include "DAP.h"

/** AI:Arm 的命令入口不接收缓冲区长度，执行前先检查整包的读写边界。
 * @param p 完整 USB 请求数据。@param size 实际收到的字节数。
 * @return 仅当所有子命令及最大响应都能放入单包时返回真。
 */
static inline bool packet_fits(const uint8_t *p, unsigned size)
{
    if (!size || size > DAP_PACKET_SIZE) return false;
    unsigned in = 0, out = 0, commands = 1;
    if (p[0] == ID_DAP_ExecuteCommands) {
        if (size < 2) return false;
        commands = p[1];
        in = out = 2;
    }
    while (commands--) {
        if (in >= size) return false;
        unsigned cmd = p[in++];
        out += 2;
        switch (cmd) {
        case ID_DAP_Info:
            in++;
            out += sizeof(DAP_PRODUCT); /* AI:最长信息为含结束符的产品名。 */
            break;
        case ID_DAP_Disconnect: break;
        case ID_DAP_ResetTarget: out++; break;
        case ID_DAP_Connect:
        case ID_DAP_SWD_Configure: in++; break;
        case ID_DAP_HostStatus:
        case ID_DAP_Delay: in += 2; break;
        case ID_DAP_SWJ_Clock: in += 4; break;
        case ID_DAP_WriteABORT:
        case ID_DAP_TransferConfigure: in += 5; break;
        case ID_DAP_SWJ_Pins: in += 6; break;
        case ID_DAP_SWJ_Sequence:
            if (in >= size) return false;
            in += 1 + ((p[in] ? p[in] : 256U) + 7) / 8;
            break;
        case ID_DAP_SWD_Sequence: {
            if (in >= size) return false;
            unsigned count = p[in++];
            while (count--) {
                if (in >= size) return false;
                unsigned flags = p[in++];
                unsigned bits = flags & SWD_SEQUENCE_CLK;
                unsigned bytes = ((bits ? bits : 64U) + 7) / 8;
                if (flags & SWD_SEQUENCE_DIN) out += bytes;
                else in += bytes;
            }
            break;
        }
        case ID_DAP_TransferBlock: {
            if (in + 4 > size) return false;
            unsigned count = p[in+1] | (p[in+2] << 8);
            unsigned flags = p[in+3];
            in += 4;
            out += 2;
            if (flags & DAP_TRANSFER_RnW) out += count * 4;
            else in += count * 4;
            break;
        }
        case ID_DAP_Transfer: {
            if (in + 2 > size) return false;
            unsigned count = p[in+1];
            in += 2;
            out++;
            while (count--) {
                if (in >= size) return false;
                unsigned flags = p[in++];
                if (!(flags & DAP_TRANSFER_RnW) || (flags & DAP_TRANSFER_MATCH_VALUE)) in += 4;
                else out += 4;
                if (flags & DAP_TRANSFER_TIMESTAMP) out += 4;
            }
            break;
        }
        default: return false;
        }
        if (in > size || out > DAP_PACKET_SIZE) return false;
    }
    return true;
}
