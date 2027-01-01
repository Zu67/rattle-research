// void rattle_call_fast(const uint64_t *args, void *fn, uintptr_t stack_limit)
// System V AMD64 ABI. Only r15 among callee-saved registers needs saving.
    .text
    .globl rattle_call_fast
    .type rattle_call_fast, @function
    .p2align 4
rattle_call_fast:
    .cfi_startproc
    pushq %r15
    .cfi_def_cfa_offset 16
    .cfi_offset %r15, -16
    movq  %rdi, %r10
    movq  %rsi, %r11
    movq  %rdx, %r15
    // 14 stack arguments = 112 bytes; rsp remains 16-byte aligned.
    subq  $112, %rsp
    .cfi_def_cfa_offset 128
    movq  48(%r10), %rax
    movq  %rax, 0(%rsp)
    movq  56(%r10), %rax
    movq  %rax, 8(%rsp)
    movq  64(%r10), %rax
    movq  %rax, 16(%rsp)
    movq  72(%r10), %rax
    movq  %rax, 24(%rsp)
    movq  80(%r10), %rax
    movq  %rax, 32(%rsp)
    movq  88(%r10), %rax
    movq  %rax, 40(%rsp)
    movq  96(%r10), %rax
    movq  %rax, 48(%rsp)
    movq  104(%r10), %rax
    movq  %rax, 56(%rsp)
    movq  112(%r10), %rax
    movq  %rax, 64(%rsp)
    movq  120(%r10), %rax
    movq  %rax, 72(%rsp)
    movq  128(%r10), %rax
    movq  %rax, 80(%rsp)
    movq  136(%r10), %rax
    movq  %rax, 88(%rsp)
    movq  144(%r10), %rax
    movq  %rax, 96(%rsp)
    movq  152(%r10), %rax
    movq  %rax, 104(%rsp)

    movq   0(%r10), %rdi
    movq   8(%r10), %rsi
    movq  16(%r10), %rdx
    movq  24(%r10), %rcx
    movq  32(%r10), %r8
    movq  40(%r10), %r9
    call  *%r11
    addq  $112, %rsp
    .cfi_def_cfa_offset 16
    popq  %r15
    .cfi_def_cfa_offset 8
    .cfi_restore %r15
    ret
    .cfi_endproc
    .size rattle_call_fast, .-rattle_call_fast
    .section .note.GNU-stack,"",@progbits
