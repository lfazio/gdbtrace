# Démo RISC-V pour QEMU virt (rv32imac) : python -m gdbtrace examples/riscv/demo.elf
CC     = riscv64-unknown-elf-gcc
FLAGS  = -march=rv32imac_zicsr -mabi=ilp32 -g3 -O0 -ffreestanding -Wall
LDFLAGS = -nostdlib -nostartfiles -Wl,--no-warn-rwx-segments

all: demo.elf

demo.elf: start.S main.c link.ld
	$(CC) $(FLAGS) $(LDFLAGS) -T link.ld start.S main.c -o $@ -lgcc

clean:
	rm -f demo.elf
