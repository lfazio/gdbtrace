# Démo des fautes : faults-m3.elf (QEMU mps2-an385, Cortex-M3), faults-m0.elf (QEMU
# microbit, Cortex-M0) et faults-m55.elf (QEMU mps3-an547, Cortex-M55, MPU ARMv8-M), mêmes sources.
# Sur carte (`make cartes`) : faults-f746, -f446, -l476, -f072.elf (flash) et faults-n6.elf (RAM,
# chargé par ST-LINK_gdbserver --ram-boot), avec l'édition de liens du firmware de test.
CC      = arm-none-eabi-gcc
FLAGS   = -mthumb -g3 -O0 -ffreestanding -Wall
LDFLAGS = -nostdlib -Wl,--gc-sections
SRC     = startup.c main.c

all: faults-m3.elf faults-m0.elf faults-m55.elf
cartes: faults-f746.elf faults-f446.elf faults-l476.elf faults-f072.elf faults-f100.elf faults-l031.elf faults-n6.elf

faults-m3.elf: $(SRC) ../firmware/link.ld Makefile
	$(CC) -mcpu=cortex-m3 $(FLAGS) $(LDFLAGS) -T ../firmware/link.ld $(SRC) -o $@ -lgcc

faults-m0.elf: $(SRC) ../m0plus/link.ld Makefile
	$(CC) -mcpu=cortex-m0 $(FLAGS) $(LDFLAGS) -T ../m0plus/link.ld $(SRC) -o $@ -lgcc

faults-m55.elf: $(SRC) link-an547.ld Makefile
	$(CC) -mcpu=cortex-m55 -mfloat-abi=soft $(FLAGS) $(LDFLAGS) -T link-an547.ld $(SRC) -o $@ -lgcc

# adresses de la carte : BAD_ADDRESS (sans mémoire), début du code et de la RAM (régions MPU)
BOARD = -DBAD_ADDRESS=$(1) -DCODE_BASE=$(2) -DRAM_BASE=0x20000000u

faults-f746.elf: $(SRC) ../nucleo-f746/link.ld Makefile
	$(CC) -mcpu=cortex-m7 -mfloat-abi=soft $(call BOARD,0x30000000u,0x08000000u) $(FLAGS) $(LDFLAGS) \
	  -T ../nucleo-f746/link.ld $(SRC) -o $@ -lgcc

faults-f446.elf: $(SRC) ../nucleo-f446/link.ld Makefile
	$(CC) -mcpu=cortex-m4 -mfloat-abi=soft $(call BOARD,0x30000000u,0x08000000u) $(FLAGS) $(LDFLAGS) \
	  -T ../nucleo-f446/link.ld $(SRC) -o $@ -lgcc

faults-l476.elf: $(SRC) ../nucleo-l476/link.ld Makefile
	$(CC) -mcpu=cortex-m4 -mfloat-abi=soft $(call BOARD,0x30000000u,0x08000000u) $(FLAGS) $(LDFLAGS) \
	  -T ../nucleo-l476/link.ld $(SRC) -o $@ -lgcc

faults-f072.elf: $(SRC) ../nucleo-f072/link.ld Makefile
	$(CC) -mcpu=cortex-m0 $(call BOARD,0x30000000u,0x08000000u) $(FLAGS) $(LDFLAGS) \
	  -T ../nucleo-f072/link.ld $(SRC) -o $@ -lgcc

faults-f100.elf: $(SRC) ../vldiscovery-f100/link.ld Makefile
	$(CC) -mcpu=cortex-m3 $(call BOARD,0x30000000u,0x08000000u) $(FLAGS) $(LDFLAGS) \
	  -T ../vldiscovery-f100/link.ld $(SRC) -o $@ -lgcc

faults-l031.elf: $(SRC) ../nucleo-l031/link.ld Makefile
	$(CC) -mcpu=cortex-m0plus $(call BOARD,0x30000000u,0x08000000u) $(FLAGS) $(LDFLAGS) \
	  -T ../nucleo-l031/link.ld $(SRC) -o $@ -lgcc

faults-n6.elf: $(SRC) ../nucleo-n6/link.ld Makefile
	$(CC) -mcpu=cortex-m55 -mfloat-abi=soft -DIMAGE_IN_RAM -DBAD_ADDRESS=0x34800000u $(FLAGS) $(LDFLAGS) \
	  -T ../nucleo-n6/link.ld $(SRC) -o $@ -lgcc

.PHONY: all cartes clean
clean:
	rm -f faults-m3.elf faults-m0.elf faults-m55.elf faults-f746.elf faults-f446.elf faults-l476.elf faults-f072.elf faults-f100.elf faults-l031.elf faults-n6.elf
