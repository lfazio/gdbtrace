# Démo Zephyr de GdbTrace (QEMU mps2-an385, Cortex-M3) : make -C examples/zephyr
cmake_minimum_required(VERSION 3.20.0)
find_package(Zephyr REQUIRED HINTS $ENV{ZEPHYR_BASE})
project(gdbtrace_zephyr)
target_sources(app PRIVATE src/main.c)
