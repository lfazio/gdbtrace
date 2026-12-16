# Démos RISC-V pour QEMU virt (rv32imac) : python -m gdbtrace examples/riscv/demo.elf
# freertos.elf : la démo FreeRTOS de ../freertos (mêmes tâches, main.c partagé) sur le port
# GCC/RISC-V (minuterie du CLINT), pour la vue RTOS d'un RISC-V.
CC     = riscv64-unknown-elf-gcc
FLAGS  = -march=rv32imac_zicsr -mabi=ilp32 -g3 -O0 -ffreestanding -Wall
LDFLAGS = -nostdlib -nostartfiles -Wl,--no-warn-rwx-segments

K       = ../freertos/FreeRTOS-Kernel
P       = $(K)/portable/GCC/RISC-V
RTOS_FLAGS = $(FLAGS) -DGDBTRACE_FREERTOS -I. -I$(K)/include -I$(P) \
             -I$(P)/chip_specific_extensions/RISCV_MTIME_CLINT_no_extensions
RTOS_SRC = start.S ../freertos/main.c ../common/gdbtrace_rtt.c ../common/gdbtrace_task_log.c \
           $(K)/tasks.c $(K)/queue.c $(K)/list.c $(K)/timers.c \
           $(P)/port.c $(P)/portASM.S $(K)/portable/MemMang/heap_4.c

all: demo.elf freertos.elf

demo.elf: start.S main.c link.ld
	$(CC) $(FLAGS) $(LDFLAGS) -T link.ld start.S main.c -o $@ -lgcc

# bibliothèque C (memset, memcpy) : picolibc (apt picolibc-riscv64-unknown-elf)
freertos.elf: $(RTOS_SRC) FreeRTOSConfig.h link.ld
	$(CC) $(RTOS_FLAGS) -nostartfiles --specs=picolibc.specs -T link.ld \
	    -Wl,--gc-sections,--no-warn-rwx-segments $(RTOS_SRC) -o $@ -lc -lgcc

clean:
	rm -f demo.elf freertos.elf
