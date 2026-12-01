/* QEMU virt (rv32) : RAM à 0x80000000 ; l'image y est chargée par QEMU (-bios none -kernel). */
MEMORY
{
    RAM (rwx) : ORIGIN = 0x80000000, LENGTH = 16M
}
ENTRY(_start)
SECTIONS
{
    .text : { KEEP(*(.text.start)) *(.text*) *(.rodata*) *(.srodata*) . = ALIGN(4); } > RAM
    .data : { _sdata = .; *(.data*) *(.sdata*) . = ALIGN(4); _edata = .; } > RAM
    .bss : { _sbss = .; *(.bss*) *(.sbss*) *(COMMON) . = ALIGN(4); _ebss = .; } > RAM
    . = ALIGN(16);
    . += 0x4000;
    _stack_top = .;
    __global_pointer$ = _sdata + 0x800;
}
