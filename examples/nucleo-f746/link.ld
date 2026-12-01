/* STM32F746ZG : flash 1 Mo @0x08000000 ; DTCM 64 Ko @0x20000000, puis SRAM1 + SRAM2 (256 Ko).
 * Données et pile en DTCM, que le D-cache ne met jamais en cache ; en SRAM1 (écriture différée),
 * seulement la ligne de test du cache (.cache_probe). */
MEMORY
{
  FLASH (rx)  : ORIGIN = 0x08000000, LENGTH = 1M
  RAM   (rwx) : ORIGIN = 0x20000000, LENGTH = 64K
  SRAM  (rwx) : ORIGIN = 0x20010000, LENGTH = 256K
}
ENTRY(Reset_Handler)
_estack = ORIGIN(RAM) + LENGTH(RAM);
SECTIONS
{
  .isr_vector : { KEEP(*(.isr_vector)) } > FLASH
  .text : { *(.text*) *(.rodata*) . = ALIGN(4); } > FLASH
  .ARM.exidx : { *(.ARM.exidx* .gnu.linkonce.armexidx.*) } > FLASH
  _etext = ALIGN(4);
  .data : AT(_etext) { _sdata = .; *(.data*) . = ALIGN(4); _edata = .; } > RAM
  .bss  : { _sbss = .; *(.bss*) *(COMMON) . = ALIGN(4); _ebss = .; } > RAM
  .cache_probe (NOLOAD) : { KEEP(*(.cache_probe)) } > SRAM
}
