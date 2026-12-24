# Firmware de test gdbtrace pour RP2350 : construit par le Pico SDK, appelé par le Makefile
# (make -C examples/rp2350). Le SDK, le noyau et le port gardent son optimisation ; la démo et
# FreeRTOS sont en -O0, comme sur les autres cartes.
cmake_minimum_required(VERSION 3.13)
include(${PICO_SDK_PATH}/external/pico_sdk_import.cmake)
project(rp2350 C CXX ASM)
set(CMAKE_BUILD_TYPE RelWithDebInfo)
pico_sdk_init()

set(K ${CMAKE_CURRENT_LIST_DIR}/../freertos/FreeRTOS-Kernel)
# port ARM_CM33_NTZ : port.c, portasm.c, portasm.h et portmacrocommon.h sont ceux de la N6
# (ARM_CM55_NTZ, même version du noyau, identiques) ; seul portmacro.h diffère (FreeRTOS-port/).
set(P ${CMAKE_CURRENT_LIST_DIR}/../nucleo-n6/FreeRTOS-port)
set(DEMO_SRCS
    board.c ../freertos/main.c ../common/gdbtrace_rtt.c ../common/gdbtrace_task_log.c
    ${K}/tasks.c ${K}/queue.c ${K}/list.c ${K}/timers.c ${K}/portable/MemMang/heap_4.c
    ${P}/port.c ${P}/portasm.c)

add_executable(rp2350 ${DEMO_SRCS})
set_source_files_properties(${DEMO_SRCS} PROPERTIES COMPILE_OPTIONS "-O0;-g3")
# ordre voulu : notre portmacro.h avant celui de la N6
target_include_directories(rp2350 PRIVATE
    ${CMAKE_CURRENT_LIST_DIR} ${CMAKE_CURRENT_LIST_DIR}/FreeRTOS-port ${K}/include ${P})
target_compile_definitions(rp2350 PRIVATE
    GDBTRACE_CLK_KHZ=${GDBTRACE_CLK_KHZ}
    PICO_TIME_DEFAULT_ALARM_POOL_DISABLED=1)    # pas d'interruption du timer du SDK
target_link_libraries(rp2350 pico_stdlib pico_multicore)
target_link_options(rp2350 PRIVATE -Wl,-u,__trace_buffer__)   # section du SDK sans KEEP : --gc-sections l'ôterait
pico_enable_stdio_uart(rp2350 0)                # GPIO 0 et 1 : 1 est TRACECLK
pico_enable_stdio_usb(rp2350 0)
pico_add_extra_outputs(rp2350)                  # rp2350.uf2

# démos des fautes et du terminal (../faults, ../terminal), comme sur les cartes Nucleo
# (tests/test_board_faults.py) : adresse sans mémoire, début de la flash (XIP) et de la SRAM
set(FAULT_SRCS ../faults/main.c faults_board.c)
set(TERMINAL_SRCS ../terminal/main.c ../common/gdbtrace_rtt.c)
set_source_files_properties(${FAULT_SRCS} ${TERMINAL_SRCS} PROPERTIES COMPILE_OPTIONS "-O0;-g3")
add_executable(faults ${FAULT_SRCS})
target_compile_definitions(faults PRIVATE
    BAD_ADDRESS=0x30000000u CODE_BASE=0x10000000u RAM_BASE=0x20000000u
    PICO_TIME_DEFAULT_ALARM_POOL_DISABLED=1)
add_executable(terminal ${TERMINAL_SRCS})
target_compile_definitions(terminal PRIVATE PICO_TIME_DEFAULT_ALARM_POOL_DISABLED=1)
foreach(demo faults terminal)
    target_link_libraries(${demo} pico_stdlib)
    pico_enable_stdio_uart(${demo} 0)
    pico_enable_stdio_usb(${demo} 0)
endforeach()
