set(DAP_ROOT "D:/Application/MDK/install/ARM/PACK/ARM/CMSIS/5.8.0/CMSIS/DAP/Firmware"
    CACHE PATH "Arm CMSIS 5.8.0 DAP firmware")

# AI:只在构建目录替换 Cortex-M 的慢速和快速延时段，保留 Keil 安装文件。
file(READ "${DAP_ROOT}/Include/DAP.h" dap_header)
string(FIND "${dap_header}" "// Configurable delay for clock generation" delay_start)
string(FIND "${dap_header}" "#ifdef  __cplusplus" delay_end REVERSE)
if(delay_start LESS 0 OR delay_end LESS_EQUAL delay_start)
    message(FATAL_ERROR "Expected CMSIS 5.8.0 DAP.h")
endif()
string(SUBSTRING "${dap_header}" 0 ${delay_start} prefix)
string(SUBSTRING "${dap_header}" ${delay_end} -1 suffix)
string(REPLACE "#include \"cmsis_compiler.h\"" "#include \"DAP_config.h\"" prefix "${prefix}")
file(CONFIGURE OUTPUT "${CMAKE_CURRENT_BINARY_DIR}/DAP.h"
    CONTENT "@prefix@// AI:ESP32-S3 版本的延时由 DAP_config.h 提供。\n@suffix@" @ONLY)

# AI:与 Arm 新版一致，在尝试传输前计数，避免无应答时重复跳过当前请求。
file(READ "${DAP_ROOT}/Source/DAP.c" dap_original)
string(REPLACE "for (; request_count != 0U; request_count--) {\n    request_value = *request++;"
    "while (request_count != 0U) {\n    request_count--;\n    request_value = *request++;"
    dap_source "${dap_original}")
if(dap_source STREQUAL dap_original)
    message(FATAL_ERROR "Expected CMSIS 5.8.0 transfer loop")
endif()
# AI:仅在目标应答 WAIT 且主机仍允许重试时插入间隔，保留原有次数与终止检查。
string(REPLACE "(response_value == DAP_TRANSFER_WAIT) && retry-- && !DAP_TransferAbort"
    "(response_value == DAP_TRANSFER_WAIT) && retry-- && (probe_wait_interval(DAP_Data.transfer.retry_count - retry), !DAP_TransferAbort)"
    dap_paced "${dap_source}")
if(dap_paced STREQUAL dap_source)
    message(FATAL_ERROR "Expected CMSIS 5.8.0 WAIT checks")
endif()
file(CONFIGURE OUTPUT "${CMAKE_CURRENT_BINARY_DIR}/DAP.c"
    CONTENT "// AI:调整失败传输的剩余计数及 WAIT 间隔。\n@dap_paced@" @ONLY)

# AI:只替换高速移位实现，Arm 仍负责时钟选择、普通档传输和协议重试。
file(READ "${DAP_ROOT}/Source/SW_DP.c" swd_original)
string(REPLACE "SWD_TransferFunction(Fast)" "#include \"swd_fast.h\""
    swd_source "${swd_original}")
if(swd_source STREQUAL swd_original)
    message(FATAL_ERROR "Expected CMSIS 5.8.0 SWD fast transfer")
endif()
file(CONFIGURE OUTPUT "${CMAKE_CURRENT_BINARY_DIR}/SW_DP.c"
    CONTENT "// AI:高速档使用 S3 专用 GPIO。\n@swd_source@" @ONLY)

idf_component_register(SRCS "probe.c" "${CMAKE_CURRENT_BINARY_DIR}/DAP.c" "${CMAKE_CURRENT_BINARY_DIR}/SW_DP.c"
    INCLUDE_DIRS "." "${CMAKE_CURRENT_BINARY_DIR}"
    REQUIRES esp_driver_gpio esp_timer esp_hw_support)
