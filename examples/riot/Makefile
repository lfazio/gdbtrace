# Démo RIOT de GdbTrace : threads, messages, mutex, journal des changements de thread.
# Sources de RIOT : tools/fetch_riot.sh (dans .cache/riot). Par défaut, carte micro:bit
# (nRF51822, Cortex-M0), émulée par QEMU (-M microbit) ; BOARD=nucleo-f446re… pour une carte.
APPLICATION = gdbtrace-riot
BOARD ?= microbit
RIOTBASE ?= $(CURDIR)/../../.cache/riot
# noms et piles des threads (thread_t.name, stack_start, stack_size ; piles remplies)
DEVELHELP ?= 1
QUIET ?= 1
USEMODULE += ztimer_msec ztimer_usec sched_cb core_msg core_mutex
# ztimer_msec sur periph_timer (TIMER), pas sur le RTC du nRF51 : QEMU microbit ne l'émule pas
USEMODULE += ztimer_no_periph_rtt
# détenteur des mutex (mutex_t.owner), montré par GdbTrace
USEMODULE += core_mutex_priority_inheritance
CFLAGS += -O1 -g3 -fno-inline-functions-called-once
# journal des changements de thread (task_log.c) : 128 entrées, 1 Ko de RAM
CFLAGS += -DGDBTRACE_TASK_LOG_SIZE=128u
# bibliothèque C : newlib si la chaîne l'a, sinon picolibc (Debian forky n'a plus newlib pour
# arm-none-eabi, son gcc recommande picolibc) ; même choix que ../freertos
ifeq (,$(filter /%,$(shell arm-none-eabi-gcc -print-file-name=nano.specs)))
FEATURES_REQUIRED += picolibc
endif
include $(RIOTBASE)/Makefile.include

# ELF à un nom fixe : riot.elf pour la carte par défaut (tests/test_riot.py), riot-<carte>.elf
# sinon (configs/nucleo-f446re-riot.yaml…)
RIOT_ELF = $(if $(filter microbit,$(BOARD)),riot.elf,riot-$(BOARD).elf)
all: $(RIOT_ELF)
$(RIOT_ELF): $(ELFFILE)
	cp $(ELFFILE) $@
