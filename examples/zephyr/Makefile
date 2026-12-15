# Démo Zephyr de GdbTrace. Sources : tools/fetch_zephyr.sh (dans .cache/zephyr) ; il faut
# cmake, ninja, dtc et les paquets Python de Zephyr. Compilée par arm-none-eabi-gcc.
ROOT          := $(abspath ../..)
ZEPHYR_BASE   ?= $(ROOT)/.cache/zephyr/zephyr
PYTHON        ?= $(firstword $(wildcard $(ROOT)/.venv/bin/python) python3)
BUILD         ?= build
export ZEPHYR_BASE
export ZEPHYR_TOOLCHAIN_VARIANT ?= gnuarmemb
export GNUARMEMB_TOOLCHAIN_PATH ?= $(patsubst %/bin/arm-none-eabi-gcc,%,$(shell command -v arm-none-eabi-gcc))

zephyr.elf: src/main.c prj.conf CMakeLists.txt
	cmake -S . -B $(BUILD) -G Ninja -DBOARD=mps2/an385 -DPython3_EXECUTABLE=$(PYTHON) > /dev/null
	ninja -C $(BUILD) > /dev/null
	cp $(BUILD)/zephyr/zephyr.elf $@

clean:
	rm -rf $(BUILD) zephyr.elf
