@ Entry point of the programs, for QNX 6.5 on ARM. Takes the same steps as the unit's own programs:
@ find argc, argv, envp and auxv on the stack, call _init_libc, then main, then exit.
    .syntax unified
    .arm
    .text
    .globl _start
_start:
    mov   r4, r0
    ldr   r0, [sp]
    add   r1, sp, #4
    add   r2, r1, r0, lsl #2
    add   r2, r2, #4
    mov   r3, r2
1:  ldr   ip, [r3], #4
    teq   ip, #0
    bne   1b
    str   r4, [sp, #-4]!
    mov   r4, r0
    mov   r5, r1
    mov   r6, r2
    bl    _init_libc
    add   sp, sp, #4
    bic   sp, sp, #7
    mov   r0, r4
    mov   r1, r5
    mov   r2, r6
    bl    main
    bl    exit
2:  b     2b

    @ The note about the stack size that the unit's own programs carry
    .section .note, "a", %note
    .align 2
    .long 4, 8, 3
    .asciz "QNX"
    .long 0, 0x1000
