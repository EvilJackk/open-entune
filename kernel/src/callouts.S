// Board call-outs for the QNX 6.5 kernel on the QEMU machine "vexpress-a15": interrupt controller
// GICv2, serial line PL011, ARM generic timer. startup.c copies them into the system page and the
// kernel calls them there, so they must not refer to anything by address. Own code. The rules are
// the ones of the Apache-licensed QNX startup library.

	.syntax unified
	.arm
	.arch armv7-a
	.arch_extension virt
	.section .rodata.callouts,"a"

// Virtual addresses, the same as DEVICES in startup.c
	.equ INTERRUPTS, 0xfc7f0000       // interrupt controller, shared part
	.equ CPU_INTERRUPTS, 0xfc7f1000   // interrupt controller, part of this processor
	.equ UART, 0xfc7f2000
	.equ BOARD_REGISTERS, 0xfc7f3000

// Registers of these devices
	.equ BOARD_DATA, 0xa0
	.equ BOARD_COMMAND, 0xa4
	.equ UART_FLAGS, 0x18
	.equ UART_EMPTY, 0x10             // nothing received
	.equ UART_FULL, 0x20              // no room to send
	.equ IRQ_ENABLE, 0x100
	.equ IRQ_DISABLE, 0x180
	.equ IRQ_SIGNAL, 0xf00
	.equ CPU_IRQ_ACKNOWLEDGE, 0xc
	.equ CPU_IRQ_END, 0x10

// Fields of the system page, see system_page.h
	.equ TIME_TIMER_LOAD, 0x30
	.equ SYSTEM_PAGE_SMP, 0x38
	.equ SMP_START_ADDRESS, 4
	.equ SMP_PENDING, 8

	.macro CALLOUT name
	.globl callout_\name
	.globl callout_\name\()_end
	.balign 8
callout_\name:
	.endm

	.macro END name
	.balign 4
callout_\name\()_end:
	.endm

	.macro load register, value
	movw \register,#(\value & 0xffff)
	movt \register,#(\value >> 16)
	.endm

// Writes the bit of interrupt \number to the registers that start at \first. Uses r2 and r3.
	.macro write_bit number, first, controller
	and  r2,\number,#0x1f
	mov  r3,#1
	lsl  r3,r3,r2
	lsr  r2,\number,#5
	lsl  r2,r2,#2
	add  r2,r2,#\first
	str  r3,[\controller,r2]
	.endm

// ---- Board ----

// (system page, abnormal): switches the board off, which ends QEMU.
	CALLOUT reboot
	load ip,BOARD_REGISTERS
	mov  r0,#0
	str  r0,[ip,#BOARD_DATA]
	load r0,0xc0800000
	str  r0,[ip,#BOARD_COMMAND]
1:	wfi
	b    1b
	END reboot

// Nothing to do: waits for an interrupt.
	CALLOUT power
	dsb
	wfi
	mov  r0,#0
	bx   lr
	END power

// ---- Timer: the virtual timer of the processor ----
// "p15,0,..,c14,c3,1" is its control register, "p15,1,..,c14" the time and "p15,3,..,c14" the
// time of the next tick.

// (system page, time section): next tick = now + timer_load
	CALLOUT timer_load
	mov  r0,#0
	mcr  p15,0,r0,c14,c3,1
	ldr  ip,[r1,#TIME_TIMER_LOAD]
	isb
	mrrc p15,1,r0,r1,c14
	adds r0,r0,ip
	adc  r1,r1,#0
	mcrr p15,3,r0,r1,c14
	mov  r0,#1
	mcr  p15,0,r0,c14,c3,1
	isb
	bx   lr
	END timer_load

// On every tick: next tick += timer_load. This also clears the interrupt.
	CALLOUT timer_reload
	ldr  ip,[r1,#TIME_TIMER_LOAD]
	mrrc p15,3,r0,r1,c14
	adds r0,r0,ip
	adc  r1,r1,#0
	mcrr p15,3,r0,r1,c14
	isb
	mov  r0,#1
	bx   lr
	END timer_reload

// Timer cycles since the last tick
	CALLOUT timer_value
	ldr  ip,[r1,#TIME_TIMER_LOAD]
	mrrc p15,1,r0,r1,c14
	mrrc p15,3,r2,r3,c14
	add  r0,r0,ip
	sub  r0,r0,r2
	bx   lr
	END timer_value

	CALLOUT clock_cycles
	mrrc p15,1,r0,r1,c14
	bx   lr
	END clock_cycles

// ---- Serial line ----

// (system page, character)
	CALLOUT display_char
	load ip,UART
1:	ldr  r3,[ip,#UART_FLAGS]
	tst  r3,#UART_FULL
	bne  1b
	str  r1,[ip]
	bx   lr
	END display_char

// Returns a character or -1.
	CALLOUT poll_key
	load ip,UART
	ldr  r3,[ip,#UART_FLAGS]
	tst  r3,#UART_EMPTY
	ldrbeq r0,[ip]
	mvnne r0,#0
	bx   lr
	END poll_key

	CALLOUT break_detect
	mov  r0,#0
	bx   lr
	END break_detect

// ---- Caches and page tables ----

// (address | address space, does the page need a cache flush)
	CALLOUT page_flush
	mov  r2,r0
	teq  r1,#0
	beq  1f
	bic  r0,r0,#0xff
	mov  r1,#4096
0:	mcr  p15,0,r0,c7,c14,1            // write back the data cache line and drop it
	mcr  p15,0,r0,c7,c5,1             // drop the instruction cache line
	add  r0,r0,#64
	subs r1,r1,#64
	bne  0b
	dsb
	isb
1:	mcr  p15,0,r2,c8,c3,1             // forget the address translation, on all processors
	dsb
	mcr  p15,0,r1,c7,c1,6             // forget the branch predictions, on all processors
	dsb
	isb
	mov  r0,#0
	bx   lr
	END page_flush

	CALLOUT page_flush_deferred
	bx   lr
	END page_flush_deferred

// ---- Interrupts ----

// The kernel pastes interrupt_identify and interrupt_finish into its own code, so they do not
// return. r5: system page, r7: mask count, r4: number of the interrupt.

// Gets the number, 0 for a signal of another processor and -1 for none. Masks the interrupt.
	CALLOUT interrupt_identify
	load r0,CPU_INTERRUPTS
	load r1,INTERRUPTS
	ldr  r4,[r0,#CPU_IRQ_ACKNOWLEDGE]
	bics ip,r4,#0x1c00                // the number without the sending processor
	streq r4,[r0,#CPU_IRQ_END]
	mov  r4,ip
	beq  0f
	movw ip,#0x3ff                    // none
	teq  r4,ip
	mvneq r4,#0
	beq  0f
	write_bit r4,IRQ_DISABLE,r1
	str  r4,[r0,#CPU_IRQ_END]
0:
	END interrupt_identify

// Unmasks the interrupt if nobody else masked it.
	CALLOUT interrupt_finish
	teq  r4,#0
	beq  0f
	teq  r7,#0
	bne  0f
	load r0,INTERRUPTS
	write_bit r4,IRQ_ENABLE,r0
0:
	END interrupt_finish

// (system page, number)
	CALLOUT interrupt_mask
	load ip,INTERRUPTS
	write_bit r1,IRQ_DISABLE,ip
	mov  r0,#0
	bx   lr
	END interrupt_mask

// (system page, number)
	CALLOUT interrupt_unmask
	load ip,INTERRUPTS
	write_bit r1,IRQ_ENABLE,ip
	mov  r0,#0
	bx   lr
	END interrupt_unmask

// (system page, interrupts section, number): number 0 is the signal between processors.
	CALLOUT interrupt_config
	teq  r2,#0
	moveq r0,#4
	movne r0,#0
	bx   lr
	END interrupt_config

// (system page, processor, command, address of the waiting commands of that processor): adds the
// command and sends signal 0 if no other command was waiting.
	CALLOUT send_signal
	push {r4,r5,lr}
	load ip,INTERRUPTS
	mrs  r5,cpsr
	cpsid i
0:	ldrex r0,[r3]
	orr  r4,r0,r2
	strex lr,r4,[r3]
	teq  lr,#1
	beq  0b
	dsb
	teq  r0,#0
	moveq r0,#0x10000
	lsleq r0,r0,r1
	streq r0,[ip,#IRQ_SIGNAL]
	msr  cpsr_cxsf,r5
	pop  {r4,r5,pc}
	END send_signal

// ---- Cache control ----

// (address, lines, flags, cache, system page): nothing to do, QEMU has no caches.
	CALLOUT cache_control
	mov  r0,r1
	bx   lr
	END cache_control

// ---- Second processor ----

// (system page, processor): the second processor waits here until the kernel gives it an address.
// The address -1 means: wait forever.
	CALLOUT smp_spin
	ldrh r2,[r0,#SYSTEM_PAGE_SMP]
	add  r2,r0,r2
	mov  r4,#0
	str  r4,[r2,#SMP_PENDING]
	dsb
	add  r3,r2,#SMP_START_ADDRESS
0:	ldr  ip,[r3]
	teq  ip,#0
	beq  0b
	ldrex ip,[r3]
	strex r2,r4,[r3]
	teq  r2,#1
	teqne ip,#0
	beq  0b
	dmb
	mvn  r2,#0
	teq  ip,r2
	movne pc,ip
	str  ip,[r3]
1:	wfi
	b    1b
	END smp_spin
