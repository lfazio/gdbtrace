# Démo Zephyr de GdbTrace (QEMU mps2-an385, Cortex-M3 ; mps2-an386, Cortex-M4F) : make -C examples/zephyr
cmake_minimum_required(VERSION 3.20.0)
find_package(Zephyr REQUIRED HINTS $ENV{ZEPHYR_BASE})
project(gdbtrace_zephyr)
target_sources(app PRIVATE src/main.c ../common/gdbtrace_task_log.c)
# zephyr-m4f.elf (fpu.conf) : thread « fpu », s16-s31 vivants d'un blocage à l'autre
if(CONFIG_FPU)
  target_sources(app PRIVATE ../common/gdbtrace_fpu.c)
  target_compile_definitions(app PRIVATE GDBTRACE_FPU_TASK)
endif()
