# Firmware de test gdbtrace pour RP2350 (deux Cortex-M33 ; carte RP2350-Zero) : la démo FreeRTOS
# de ../freertos sur le cœur 0, une boucle nue sur le cœur 1, un tampon de trace réservé
# (board.c). Construit par le Pico SDK (CMake), récupéré d'abord par tools/fetch_pico_sdk.sh.
# Image en flash (XIP), programmée par OpenOCD ; rp2350.uf2 pour le mode BOOTSEL.
# CLK_KHZ : horloge système (150 MHz ; moins pour le port de trace parallèle, TRACECLK = clk_sys / 2).
# `make probe` : rp2350-30mhz.elf, à 30 MHz, pour le port de trace capturé par une sonde debugprobe
# (configs/rp2350-zero-probe.yaml), dans son propre répertoire de construction.
# Démos des fautes et du terminal (../faults, ../terminal) par le Pico SDK : faults-rp2350.elf et
# terminal-rp2350.elf (tests/test_board_faults.py -k rp2350).
ROOT     = $(abspath ../..)
SDK     ?= $(ROOT)/.cache/pico-sdk
PICOTOOL ?= $(ROOT)/.cache/picotool/lib/cmake/picotool
BOARD   ?= waveshare_rp2350_zero
CLK_KHZ ?= 150000
NAME    ?= rp2350
B       ?= build
DEMOS   ?= faults terminal

# toujours confié à CMake, qui sait ce qui a changé (CLK_KHZ compris)
.PHONY: rp2350.elf probe clean
rp2350.elf:
	@test -f $(SDK)/pico_sdk_init.cmake || { echo "Pico SDK absent : tools/fetch_pico_sdk.sh"; exit 1; }
	@cmake -S . -B $(B) -G Ninja -DPICO_SDK_PATH=$(SDK) -Dpicotool_DIR=$(PICOTOOL) \
	    -DPICO_BOARD=$(BOARD) -DPICO_CLIB=picolibc -DGDBTRACE_CLK_KHZ=$(CLK_KHZ) > /dev/null
	@cmake --build $(B) --target rp2350 $(DEMOS)
	@cp $(B)/rp2350.elf $(NAME).elf
	@cp $(B)/rp2350.uf2 $(NAME).uf2
	@for d in $(DEMOS); do cp $(B)/$$d.elf $$d-rp2350.elf; done

probe:
	@$(MAKE) --no-print-directory CLK_KHZ=30000 B=build-30mhz NAME=rp2350-30mhz DEMOS=

clean:
	rm -rf build build-30mhz rp2350.elf rp2350.uf2 rp2350-30mhz.elf rp2350-30mhz.uf2 \
	    faults-rp2350.elf terminal-rp2350.elf
