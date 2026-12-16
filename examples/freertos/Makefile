CC      = arm-none-eabi-gcc
K       = FreeRTOS-Kernel
CFLAGS  = -mcpu=cortex-m3 -mthumb -g3 -O0 -ffreestanding -Wall \
          -I. -I$(K)/include -I$(K)/portable/GCC/ARM_CM3
# Bibliothèque C (memset, memcpy) : newlib-nano si la chaîne l'a, sinon picolibc (Debian
# forky n'a plus libnewlib-arm-none-eabi ; picolibc-arm-none-eabi la remplace).
# -print-file-name ne renvoie un chemin absolu que si le fichier existe.
LIBC    = $(if $(filter /%,$(shell $(CC) -print-file-name=nano.specs)), \
            --specs=nano.specs --specs=nosys.specs, --specs=picolibc.specs)
LDFLAGS = -nostartfiles $(LIBC) -T ../firmware/link.ld -Wl,--gc-sections

SRCS = startup.c main.c ../common/gdbtrace_rtt.c ../common/gdbtrace_task_log.c \
       $(K)/tasks.c $(K)/queue.c $(K)/list.c $(K)/timers.c \
       $(K)/portable/GCC/ARM_CM3/port.c $(K)/portable/MemMang/heap_4.c

# freertos-m4f.elf : la même démo sur un Cortex-M4F (QEMU mps2-an386, même carte mémoire que
# l'an385), port ARM_CM7 r0p1 de ../nucleo-f746 (valable sur un M4F), plus la tâche « fpu »
# (../common/gdbtrace_fpu.c : s16-s31 vivants d'un blocage à l'autre, contexte FPU sauvé).
M4F_CFLAGS = -mcpu=cortex-m4 -mthumb -mfpu=fpv4-sp-d16 -mfloat-abi=hard -g3 -O0 -ffreestanding \
          -Wall -DGDBTRACE_FPU_TASK -I. -I$(K)/include -I../nucleo-f746/FreeRTOS-port
M4F_SRCS = startup.c main.c ../common/gdbtrace_rtt.c ../common/gdbtrace_task_log.c ../common/gdbtrace_fpu.c \
       $(K)/tasks.c $(K)/queue.c $(K)/list.c $(K)/timers.c \
       ../nucleo-f746/FreeRTOS-port/port.c $(K)/portable/MemMang/heap_4.c

all: freertos.elf freertos-m4f.elf

freertos.elf: $(SRCS) FreeRTOSConfig.h ../firmware/link.ld
	$(CC) $(CFLAGS) $(LDFLAGS) $(SRCS) -o $@ -lc -lgcc

freertos-m4f.elf: $(M4F_SRCS) FreeRTOSConfig.h ../common/gdbtrace_fpu.h ../firmware/link.ld
	$(CC) $(M4F_CFLAGS) $(LDFLAGS) $(M4F_SRCS) -o $@ -lc -lgcc

clean:
	rm -f freertos.elf freertos-m4f.elf
