// First instructions of the start-up program, and the jump into the kernel.

	.syntax unified
	.arm
	.arch armv7-a
	.arch_extension virt

// Both processors start here: MMU and caches off, then into startup.c.
	.section .text.start,"ax"
	.globl _start
_start:
	cpsid if, #0x13
	mrc  p15,0,r0,c1,c0,0
	bic  r0,r0,#5
	bic  r0,r0,#0x1000
	mcr  p15,0,r0,c1,c0,0
	isb
	mrc  p15,0,r4,c0,c0,5             // number of this processor
	ands r4,r4,#3
	bne  2f
	ldr  sp,=stack_top
	bl   startup_main
1:	wfi
	b    1b

2:	ldr  sp,=second_stack_top
	mov  r0,r4
	bl   startup_ap
	b    1b

// vstart(system page, entry, cpu, first-level table | walk bits, bits to set in the control
// register): switches the MMU on and calls entry(system page, cpu).
	.globl vstart
vstart:
	mov  r4,r1
	mov  r5,r2
	mov  r6,r0
	ldr  r7,[sp]
	mcr  p15,0,r3,c2,c0,0             // both table registers
	mcr  p15,0,r3,c2,c0,1
	mov  ip,#1
	mcr  p15,0,ip,c2,c0,2             // the second one is for the upper half of the addresses
	mcr  p15,0,ip,c3,c0,0             // page permissions are checked
	mov  ip,#0
	mcr  p15,0,ip,c8,c7,0             // forget old translations, instructions and predictions
	mcr  p15,0,ip,c7,c5,0
	mcr  p15,0,ip,c7,c5,6
	dsb
	isb
	mrc  p15,0,ip,c1,c0,0
	orr  ip,ip,r7
	mcr  p15,0,ip,c1,c0,0
	isb
	mov  r0,r6
	mov  r1,r5
	bx   r4

	.section .rodata
	.section .bss
	.balign 16
	.space 16384
stack_top:
	.space 2048
second_stack_top:
