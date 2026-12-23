/* Image non sécurisée : moitié basse de l'AXISRAM2 par son alias non sécurisé (RISAF3 et le SAU
 * l'ouvrent au monde NS) ; code et données chargés en place, pile en haut de la zone. */
MEMORY
{
  NS_RAM (rwx) : ORIGIN = 0x24100000, LENGTH = 512K
}
ENTRY(NS_Reset_Handler)
_ns_estack = ORIGIN(NS_RAM) + LENGTH(NS_RAM);
SECTIONS
{
  .isr_vector : { KEEP(*(.isr_vector)) } > NS_RAM
  .text : { *(.text*) *(.rodata*) . = ALIGN(4); } > NS_RAM
  .data : { *(.data*) . = ALIGN(4); } > NS_RAM
  .bss  : { _ns_sbss = .; *(.bss*) *(COMMON) . = ALIGN(4); _ns_ebss = .; } > NS_RAM
}
