# Démo de la vue Terminal (semihosting, RTT) pour QEMU mps2-an385 (Cortex-M3) ; sur carte
# (`make cartes`) : terminal-f746, -f446, -f072.elf (flash, semihosting d'OpenOCD).
CC      = arm-none-eabi-gcc
CFLAGS  = -mthumb -g3 -O0 -ffreestanding -Wall
LDFLAGS = -nostdlib -Wl,--gc-sections
SRC     = ../firmware/startup.c main.c ../common/gdbtrace_rtt.c

terminal.elf: $(SRC) ../common/gdbtrace_rtt.h ../firmware/link.ld Makefile
	$(CC) -mcpu=cortex-m3 $(CFLAGS) $(LDFLAGS) -T ../firmware/link.ld $(SRC) -o $@ -lgcc

cartes: terminal-f746.elf terminal-f446.elf terminal-l476.elf terminal-f072.elf terminal-f100.elf terminal-l031.elf

terminal-f746.elf: $(SRC) ../common/gdbtrace_rtt.h ../nucleo-f746/link.ld Makefile
	$(CC) -mcpu=cortex-m7 -mfloat-abi=soft $(CFLAGS) $(LDFLAGS) -T ../nucleo-f746/link.ld $(SRC) -o $@ -lgcc

terminal-f446.elf: $(SRC) ../common/gdbtrace_rtt.h ../nucleo-f446/link.ld Makefile
	$(CC) -mcpu=cortex-m4 -mfloat-abi=soft $(CFLAGS) $(LDFLAGS) -T ../nucleo-f446/link.ld $(SRC) -o $@ -lgcc

terminal-l476.elf: $(SRC) ../common/gdbtrace_rtt.h ../nucleo-l476/link.ld Makefile
	$(CC) -mcpu=cortex-m4 -mfloat-abi=soft $(CFLAGS) $(LDFLAGS) -T ../nucleo-l476/link.ld $(SRC) -o $@ -lgcc

terminal-f100.elf: $(SRC) ../common/gdbtrace_rtt.h ../vldiscovery-f100/link.ld Makefile
	$(CC) -mcpu=cortex-m3 $(CFLAGS) $(LDFLAGS) -T ../vldiscovery-f100/link.ld $(SRC) -o $@ -lgcc

terminal-l031.elf: $(SRC) ../common/gdbtrace_rtt.h ../nucleo-l031/link.ld Makefile
	$(CC) -mcpu=cortex-m0plus $(CFLAGS) $(LDFLAGS) -T ../nucleo-l031/link.ld $(SRC) -o $@ -lc -lgcc

terminal-f072.elf: $(SRC) ../common/gdbtrace_rtt.h ../nucleo-f072/link.ld Makefile
	$(CC) -mcpu=cortex-m0 $(CFLAGS) $(LDFLAGS) -T ../nucleo-f072/link.ld $(SRC) -o $@ -lc -lgcc

.PHONY: cartes clean
clean:
	rm -f terminal.elf terminal-f746.elf terminal-f446.elf terminal-l476.elf terminal-f072.elf terminal-f100.elf terminal-l031.elf
