# Firmware de test gdbtrace pour Nucleo-L031K6 (STM32L031K6, Cortex-M0+) : la démo FreeRTOS de
# ../freertos (main.c, noyau, port ARM_CM0), avec la configuration et le démarrage de cette
# carte. 8 Ko de RAM : piles aux cinq huitièmes, tas de 5,5 Ko, tampon RTT de 128 octets.
CC      = arm-none-eabi-gcc
K       = ../freertos/FreeRTOS-Kernel
P       = $(K)/portable/GCC/ARM_CM0
CFLAGS  = -mcpu=cortex-m0plus -mthumb -g3 -Og -ffreestanding -Wall \
          -I. -I$(P) -I$(K)/include -DGDBTRACE_TASK_LOG_SIZE=32u \
          -DGDBTRACE_RTT_UP_SIZE=128u -DGDBTRACE_DEEP=2 '-DGDBTRACE_STACK(words)=((words)*5/8)'
# même choix de bibliothèque C que ../freertos (newlib-nano, sinon picolibc)
LIBC    = $(if $(filter /%,$(shell $(CC) -print-file-name=nano.specs)), \
            --specs=nano.specs --specs=nosys.specs, --specs=picolibc.specs)
LDFLAGS = -nostartfiles $(LIBC) -T link.ld -Wl,--gc-sections

SRCS = startup.c ../freertos/main.c ../common/gdbtrace_rtt.c ../common/gdbtrace_task_log.c \
       $(K)/tasks.c $(K)/queue.c $(K)/list.c $(K)/timers.c \
       $(P)/port.c $(P)/portasm.c $(K)/portable/MemMang/heap_4.c

nucleo-l031.elf: $(SRCS) FreeRTOSConfig.h link.ld Makefile
	$(CC) $(CFLAGS) $(LDFLAGS) $(SRCS) -o $@ -lc -lgcc

clean:
	rm -f nucleo-l031.elf
