# Démo Zephyr de GdbTrace. Sources : tools/fetch_zephyr.sh (dans .cache/zephyr) ; il faut
# cmake, ninja, dtc et les paquets Python de Zephyr. Compilée par arm-none-eabi-gcc.
# make : démos QEMU ; make nucleo : démo sur Nucleo-F446RE.
ROOT          := $(abspath ../..)
ZEPHYR_BASE   ?= $(ROOT)/.cache/zephyr/zephyr
PYTHON        ?= $(firstword $(wildcard $(ROOT)/.venv/bin/python) python3)
BUILD         ?= build
export ZEPHYR_BASE
export ZEPHYR_TOOLCHAIN_VARIANT ?= gnuarmemb
export GNUARMEMB_TOOLCHAIN_PATH ?= $(patsubst %/bin/arm-none-eabi-gcc,%,$(shell command -v arm-none-eabi-gcc))

all: zephyr.elf zephyr-m4f.elf

# Sur carte (tests/test_board_rtos.py, configs/nucleo-f446re-zephyr.yaml) : sources de hal_stm32
# (tools/fetch_zephyr.sh --stm32), pas construite par défaut.
nucleo: zephyr-nucleo-f446re.elf

zephyr.elf: src/main.c prj.conf CMakeLists.txt ../common/gdbtrace_task_log.c ../common/gdbtrace_task_log.h
	cmake -S . -B $(BUILD) -G Ninja -DBOARD=mps2/an385 -DPython3_EXECUTABLE=$(PYTHON) > /dev/null
	ninja -C $(BUILD) > /dev/null
	cp $(BUILD)/zephyr/zephyr.elf $@

# zephyr-m4f.elf : la même démo sur un Cortex-M4F (QEMU mps2-an386), CONFIG_FPU et
# CONFIG_FPU_SHARING (fpu.conf : s16-s31 d'un thread suspendu dans arch.preempt_float), plus le
# thread « fpu » (../common/gdbtrace_fpu.c).
zephyr-m4f.elf: src/main.c prj.conf fpu.conf CMakeLists.txt ../common/gdbtrace_task_log.c ../common/gdbtrace_task_log.h ../common/gdbtrace_fpu.c
	cmake -S . -B $(BUILD)-an386 -G Ninja -DBOARD=mps2/an386 -DEXTRA_CONF_FILE=fpu.conf \
	    -DPython3_EXECUTABLE=$(PYTHON) > /dev/null
	ninja -C $(BUILD)-an386 > /dev/null
	cp $(BUILD)-an386/zephyr/zephyr.elf $@

# zephyr-nucleo-f446re.elf : la démo sur Nucleo-F446RE (96 MHz, PLL sur l'horloge de 8 MHz du
# ST-LINK), FPU partagée et CONFIG_DEBUG_THREAD_INFO (nucleo.conf, threads d'OpenOCD -rtos)
zephyr-nucleo-f446re.elf: src/main.c prj.conf nucleo.conf CMakeLists.txt ../common/gdbtrace_task_log.c ../common/gdbtrace_task_log.h ../common/gdbtrace_fpu.c
	cmake -S . -B $(BUILD)-nucleo-f446re -G Ninja -DBOARD=nucleo_f446re -DEXTRA_CONF_FILE=nucleo.conf \
	    -DPython3_EXECUTABLE=$(PYTHON) > /dev/null
	ninja -C $(BUILD)-nucleo-f446re > /dev/null
	cp $(BUILD)-nucleo-f446re/zephyr/zephyr.elf $@

clean:
	rm -rf $(BUILD) $(BUILD)-an386 $(BUILD)-nucleo-f446re zephyr.elf zephyr-m4f.elf \
	    zephyr-nucleo-f446re.elf
