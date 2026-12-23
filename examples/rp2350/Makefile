# Firmware de test gdbtrace pour RP2350 (deux Cortex-M33 ; carte RP2350-Zero) : la démo FreeRTOS
# de ../freertos sur le cœur 0, une boucle nue sur le cœur 1, un tampon de trace réservé
# (board.c). Construit par le Pico SDK (CMake), récupéré d'abord par tools/fetch_pico_sdk.sh.
# Image en flash (XIP), programmée par OpenOCD ; rp2350.uf2 pour le mode BOOTSEL.
# CLK_KHZ : horloge système (150 MHz ; moins pour le port de trace parallèle, TRACECLK = clk_sys / 2).
ROOT     = $(abspath ../..)
SDK     ?= $(ROOT)/.cache/pico-sdk
PICOTOOL ?= $(ROOT)/.cache/picotool/lib/cmake/picotool
BOARD   ?= waveshare_rp2350_zero
CLK_KHZ ?= 150000
B        = build

# toujours confié à CMake, qui sait ce qui a changé (CLK_KHZ compris)
.PHONY: rp2350.elf clean
rp2350.elf:
	@test -f $(SDK)/pico_sdk_init.cmake || { echo "Pico SDK absent : tools/fetch_pico_sdk.sh"; exit 1; }
	@cmake -S . -B $(B) -G Ninja -DPICO_SDK_PATH=$(SDK) -Dpicotool_DIR=$(PICOTOOL) \
	    -DPICO_BOARD=$(BOARD) -DPICO_CLIB=picolibc -DGDBTRACE_CLK_KHZ=$(CLK_KHZ) > /dev/null
	@cmake --build $(B)
	@cp $(B)/rp2350.elf $(B)/rp2350.uf2 .

clean:
	rm -rf $(B) rp2350.elf rp2350.uf2
