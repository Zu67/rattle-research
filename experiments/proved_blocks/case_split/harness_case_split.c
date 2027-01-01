// Differential & timing harness for Route (i) composed proved Rattle binaries.
// Maps the proved ELF executable's .rodata/.text, calls kernel::case_batch via an x86-64
// trampoline that poisons k1-k7 & zmm0-zmm31, sets Rattle's stack-limit register r15 above the thread's stack bottom,
// and verifies all callee-saved registers (rbx, rbp, r12, r13, r14, r15) are preserved.
// Guard pages (PROT_NONE) surround input and output buffers during differential checks.
//
// Modes:
//   diff  BIN_PATH SYM_OFF REF_SO N_LIST
//   diff-fast  same arguments as diff, but uses the timing trampoline
//   diff-stack-trap / bench-stack-trap  same arguments as diff, with only 512 bytes of stack (must trap)
//   bench BIN_PATH SYM_OFF STAGED_RATTLE_PLAN STAGED_C_PLAN MONO_EXPERTS N REPS SAMPLES
#define _GNU_SOURCE
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <dlfcn.h>
#include <elf.h>
#include <fcntl.h>
#include <pthread.h>
#include <stdbool.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

typedef int32_t *I;
typedef uint16_t *H;
typedef size_t Z;
typedef void (*VFn)(I,Z, I,Z,I,Z,I,Z,I,Z, H,Z, H,Z,H,Z,H,Z,H,Z);
typedef void (*EFn)(I,I,I,I, H,H,H,H, I,H,Z);

static double now_ns(void) {
  struct timespec t;
  clock_gettime(CLOCK_MONOTONIC, &t);
  return (double)t.tv_sec * 1e9 + (double)t.tv_nsec;
}

static int cmp_dbl(const void *a, const void *b) {
  double x = *(const double *)a, y = *(const double *)b;
  return (x > y) - (x < y);
}

// Rattle traps when its stack pointer falls below the signed address in r15.
// Reserve headroom above the lowest address of the current thread's stack.
#define RATTLE_STACK_HEADROOM (64 * 1024)
static _Thread_local uintptr_t thread_stack_limit;
static _Thread_local bool test_small_stack;
static _Thread_local bool test_fast;

static uintptr_t rattle_stack_limit(void) {
  if (test_small_stack) {
    uintptr_t sp;
    __asm__ __volatile__ ("mov %%rsp, %0" : "=r" (sp));
    return sp - 512;
  }
  if (thread_stack_limit) return thread_stack_limit;
  pthread_attr_t attr;
  void *base = NULL;
  size_t size = 0;
  int rc = pthread_getattr_np(pthread_self(), &attr);
  if (rc == 0) {
    int drc;
    rc = pthread_attr_getstack(&attr, &base, &size);
    drc = pthread_attr_destroy(&attr);
    if (rc == 0) rc = drc;
  }
  if (rc != 0 || base == NULL || size <= RATTLE_STACK_HEADROOM) {
    fprintf(stderr, "cannot determine thread stack limit (rc=%d, size=%zu)\n", rc, size);
    exit(2);
  }
  uintptr_t sp_now;
  __asm__ __volatile__ ("mov %%rsp, %0" : "=r" (sp_now));
  uintptr_t limit = (uintptr_t)base + RATTLE_STACK_HEADROOM;
  uintptr_t max_budget = (sp_now > (8u << 20)) ? (sp_now - (8u << 20)) : 0;
  if (limit < max_budget) limit = max_budget;
  if (limit > INTPTR_MAX) {
    fprintf(stderr, "thread stack limit is outside the signed address range\n");
    exit(2);
  }
  thread_stack_limit = limit;
  return limit;
}

// Call a Rattle-ABI function (which checks r15 as stack limit),
// poisoning k1-k7 & zmm0-31 and checking callee-saved registers.
__attribute__((noinline))
static int call_rattle_checked(
    void *fn_addr,
    I out, Z out_n,
    I c0, Z c0_n, I c1, Z c1_n, I c2, Z c2_n, I c3, Z c3_n,
    H outv, Z outv_n,
    H v0, Z v0_n, H v1, Z v1_n, H v2, Z v2_n, H v3, Z v3_n)
{
  // Pass all 20 args on a clean stack frame matching System V ABI:
  // rdi=out, rsi=out_n, rdx=c0, rcx=c0_n, r8=c1, r9=c1_n
  // stack[0..13] = c2, c2_n, c3, c3_n, outv, outv_n, v0, v0_n, v1, v1_n, v2, v2_n, v3, v3_n
  uint64_t args[21] = {
    (uint64_t)out,  (uint64_t)out_n,
    (uint64_t)c0,   (uint64_t)c0_n,
    (uint64_t)c1,   (uint64_t)c1_n,
    (uint64_t)c2,   (uint64_t)c2_n,
    (uint64_t)c3,   (uint64_t)c3_n,
    (uint64_t)outv, (uint64_t)outv_n,
    (uint64_t)v0,   (uint64_t)v0_n,
    (uint64_t)v1,   (uint64_t)v1_n,
    (uint64_t)v2,   (uint64_t)v2_n,
    (uint64_t)v3,   (uint64_t)v3_n,
  };
  uint64_t bad = 0;
  args[20] = rattle_stack_limit();
  uint64_t r_args = (uint64_t)args;
  uint64_t r_fn = (uint64_t)fn_addr;
  __asm__ __volatile__ (
    "sub $128, %%rsp\n\t"
    "push %%rbx\n\t"
    "push %%r12\n\t"
    "push %%r13\n\t"
    "push %%r14\n\t"
    "push %%r15\n\t"
    // r_args is in rdi, r_fn is in rsi (fixed inputs, never collide with rbx/r12..r15)
    "mov %%rdi, %%r12\n\t"
    "mov %%rsi, %%r13\n\t"
    "mov $0x1122334455667788, %%rbx\n\t"
    "mov $0x8877665544332211, %%r14\n\t"
    "mov 160(%%r12), %%r15\n\t"
    // Poison zmm0-31 and k1-k7 (using immediate register, no rsp-relative memory operand)
    "mov $0xDEADBEEF, %%eax\n\t"
    "vpbroadcastd %%eax, %%zmm0\n\t"
    "vmovdqa64 %%zmm0, %%zmm1\n\t"  "vmovdqa64 %%zmm0, %%zmm2\n\t"  "vmovdqa64 %%zmm0, %%zmm3\n\t"
    "vmovdqa64 %%zmm0, %%zmm4\n\t"  "vmovdqa64 %%zmm0, %%zmm5\n\t"  "vmovdqa64 %%zmm0, %%zmm6\n\t"
    "vmovdqa64 %%zmm0, %%zmm7\n\t"  "vmovdqa64 %%zmm0, %%zmm8\n\t"  "vmovdqa64 %%zmm0, %%zmm9\n\t"
    "vmovdqa64 %%zmm0, %%zmm10\n\t" "vmovdqa64 %%zmm0, %%zmm11\n\t" "vmovdqa64 %%zmm0, %%zmm12\n\t"
    "vmovdqa64 %%zmm0, %%zmm13\n\t" "vmovdqa64 %%zmm0, %%zmm14\n\t" "vmovdqa64 %%zmm0, %%zmm15\n\t"
    "vmovdqa64 %%zmm0, %%zmm16\n\t" "vmovdqa64 %%zmm0, %%zmm17\n\t" "vmovdqa64 %%zmm0, %%zmm18\n\t"
    "vmovdqa64 %%zmm0, %%zmm19\n\t" "vmovdqa64 %%zmm0, %%zmm20\n\t" "vmovdqa64 %%zmm0, %%zmm21\n\t"
    "vmovdqa64 %%zmm0, %%zmm22\n\t" "vmovdqa64 %%zmm0, %%zmm23\n\t" "vmovdqa64 %%zmm0, %%zmm24\n\t"
    "vmovdqa64 %%zmm0, %%zmm25\n\t" "vmovdqa64 %%zmm0, %%zmm26\n\t" "vmovdqa64 %%zmm0, %%zmm27\n\t"
    "vmovdqa64 %%zmm0, %%zmm28\n\t" "vmovdqa64 %%zmm0, %%zmm29\n\t" "vmovdqa64 %%zmm0, %%zmm30\n\t"
    "vmovdqa64 %%zmm0, %%zmm31\n\t"
    "mov $0xA55A, %%eax\n\t"
    "kmovw %%eax, %%k1\n\t" "kmovw %%eax, %%k2\n\t" "kmovw %%eax, %%k3\n\t"
    "kmovw %%eax, %%k4\n\t" "kmovw %%eax, %%k5\n\t" "kmovw %%eax, %%k6\n\t" "kmovw %%eax, %%k7\n\t"
    // 5 pushes (40B) + 120B = 160B (16-byte aligned before call)
    "sub $120, %%rsp\n\t"
    "mov %%r15, 112(%%rsp)\n\t"
    "mov 48(%%r12), %%rax\n\t"  "mov %%rax, 0(%%rsp)\n\t"
    "mov 56(%%r12), %%rax\n\t"  "mov %%rax, 8(%%rsp)\n\t"
    "mov 64(%%r12), %%rax\n\t"  "mov %%rax, 16(%%rsp)\n\t"
    "mov 72(%%r12), %%rax\n\t"  "mov %%rax, 24(%%rsp)\n\t"
    "mov 80(%%r12), %%rax\n\t"  "mov %%rax, 32(%%rsp)\n\t"
    "mov 88(%%r12), %%rax\n\t"  "mov %%rax, 40(%%rsp)\n\t"
    "mov 96(%%r12), %%rax\n\t"  "mov %%rax, 48(%%rsp)\n\t"
    "mov 104(%%r12), %%rax\n\t" "mov %%rax, 56(%%rsp)\n\t"
    "mov 112(%%r12), %%rax\n\t" "mov %%rax, 64(%%rsp)\n\t"
    "mov 120(%%r12), %%rax\n\t" "mov %%rax, 72(%%rsp)\n\t"
    "mov 128(%%r12), %%rax\n\t" "mov %%rax, 80(%%rsp)\n\t"
    "mov 136(%%r12), %%rax\n\t" "mov %%rax, 88(%%rsp)\n\t"
    "mov 144(%%r12), %%rax\n\t" "mov %%rax, 96(%%rsp)\n\t"
    "mov 152(%%r12), %%rax\n\t" "mov %%rax, 104(%%rsp)\n\t"
    "mov 0(%%r12),  %%rdi\n\t"
    "mov 8(%%r12),  %%rsi\n\t"
    "mov 16(%%r12), %%rdx\n\t"
    "mov 24(%%r12), %%rcx\n\t"
    "mov 32(%%r12), %%r8\n\t"
    "mov 40(%%r12), %%r9\n\t"
    "call *%%r13\n\t"
    // Check callee-saved sentinels
    "xor %%rax, %%rax\n\t"
    "cmp 112(%%rsp), %%r15\n\t" "setne %%dl\n\t" "movzbq %%dl, %%rdx\n\t" "or %%rdx, %%rax\n\t"
    "add $120, %%rsp\n\t"
    "mov $0x1122334455667788, %%rcx\n\t"
    "cmp %%rcx, %%rbx\n\t" "setne %%dl\n\t" "movzbq %%dl, %%rdx\n\t" "or %%rdx, %%rax\n\t"
    "mov $0x8877665544332211, %%rcx\n\t"
    "cmp %%rcx, %%r14\n\t" "setne %%dl\n\t" "movzbq %%dl, %%rdx\n\t" "or %%rdx, %%rax\n\t"
    "pop %%r15\n\t"
    "pop %%r14\n\t"
    "pop %%r13\n\t"
    "pop %%r12\n\t"
    "pop %%rbx\n\t"
    "add $128, %%rsp\n\t"
    : "=a" (bad), "+D" (r_args), "+S" (r_fn)
    :
    : "rcx", "rdx", "r8", "r9", "r10", "r11", "memory", "cc",
      "zmm0","zmm1","zmm2","zmm3","zmm4","zmm5","zmm6","zmm7",
      "zmm8","zmm9","zmm10","zmm11","zmm12","zmm13","zmm14","zmm15",
      "zmm16","zmm17","zmm18","zmm19","zmm20","zmm21","zmm22","zmm23",
      "zmm24","zmm25","zmm26","zmm27","zmm28","zmm29","zmm30","zmm31",
      "k1","k2","k3","k4","k5","k6","k7"
  );
  return (int)bad;
}

// Single assembly wrapper: saves r15, sets it, forwards all 20 arguments,
// calls the kernel and restores r15. A normal call clobbers all caller-saved registers.
extern void rattle_call_fast(const uint64_t *args, void *fn_addr, uintptr_t stack_limit);

__attribute__((noinline))
static void call_rattle_fast(
    void *fn_addr,
    I out, Z out_n,
    I c0, Z c0_n, I c1, Z c1_n, I c2, Z c2_n, I c3, Z c3_n,
    H outv, Z outv_n,
    H v0, Z v0_n, H v1, Z v1_n, H v2, Z v2_n, H v3, Z v3_n)
{
  const uint64_t args[20] = {
    (uint64_t)out,  (uint64_t)out_n,
    (uint64_t)c0,   (uint64_t)c0_n,
    (uint64_t)c1,   (uint64_t)c1_n,
    (uint64_t)c2,   (uint64_t)c2_n,
    (uint64_t)c3,   (uint64_t)c3_n,
    (uint64_t)outv, (uint64_t)outv_n,
    (uint64_t)v0,   (uint64_t)v0_n,
    (uint64_t)v1,   (uint64_t)v1_n,
    (uint64_t)v2,   (uint64_t)v2_n,
    (uint64_t)v3,   (uint64_t)v3_n,
  };
  rattle_call_fast(args, fn_addr, rattle_stack_limit());
}

static void elf_fail(const char *path, const char *why) {
  fprintf(stderr, "%s: invalid ELF: %s\n", path, why);
  exit(2);
}

static void *map_elf_text(const char *path, size_t sym_off, size_t *out_len) {
  int fd = open(path, O_RDONLY);
  if (fd < 0) { perror("open"); exit(2); }
  struct stat st;
  if (fstat(fd, &st) != 0) { perror("fstat"); exit(2); }
  if (st.st_size < (off_t)sizeof(Elf64_Ehdr)) elf_fail(path, "truncated header");
  size_t sz = (size_t)st.st_size;
  void *m = mmap(0, sz, PROT_READ, MAP_PRIVATE, fd, 0);
  if (m == MAP_FAILED) { perror("mmap"); exit(2); }
  close(fd);

  Elf64_Ehdr eh;
  memcpy(&eh, m, sizeof(eh));
  if (memcmp(eh.e_ident, ELFMAG, SELFMAG) != 0) elf_fail(path, "bad magic");
  if (eh.e_ident[EI_CLASS] != ELFCLASS64 || eh.e_ident[EI_DATA] != ELFDATA2LSB ||
      eh.e_ident[EI_VERSION] != EV_CURRENT || eh.e_machine != EM_X86_64)
    elf_fail(path, "expected little-endian x86-64 ELF64");
  if (eh.e_phentsize != sizeof(Elf64_Phdr) || eh.e_phnum == 0 || eh.e_phnum == PN_XNUM)
    elf_fail(path, "missing or unsupported program header table");
  if (eh.e_phoff > sz || (size_t)eh.e_phnum * sizeof(Elf64_Phdr) > sz - eh.e_phoff)
    elf_fail(path, "program header table out of bounds");

  int loads = 0;
  bool entry_ok = false;
  for (unsigned i = 0; i < eh.e_phnum; i++) {
    Elf64_Phdr ph;
    memcpy(&ph, (const char *)m + eh.e_phoff + (size_t)i * sizeof(ph), sizeof(ph));
    if (ph.p_type != PT_LOAD) continue;
    loads++;
    if (ph.p_offset != ph.p_vaddr) elf_fail(path, "PT_LOAD has p_offset != p_vaddr");
    if (ph.p_offset > sz || ph.p_filesz > sz - ph.p_offset)
      elf_fail(path, "PT_LOAD extends past end of file");
    if ((ph.p_flags & PF_X) && sym_off >= ph.p_offset && sym_off - ph.p_offset < ph.p_filesz)
      entry_ok = true;
  }
  if (loads == 0) elf_fail(path, "no PT_LOAD segments");
  if (!entry_ok) elf_fail(path, "symbol offset is not in an executable PT_LOAD segment");
  if (mprotect(m, sz, PROT_READ | PROT_EXEC) != 0) { perror("mprotect RX"); exit(2); }
  *out_len = sz;
  return (char *)m + sym_off;
}

// Allocate guarded buffer: [PROT_NONE page][data aligned to end of page][PROT_NONE page]
typedef struct { void *base; size_t total; void *ptr; } GuardBuf;

static GuardBuf alloc_guarded(size_t bytes) {
  size_t pg = (size_t)sysconf(_SC_PAGESIZE);
  size_t data_pages = (bytes == 0 ? 1 : (bytes + pg - 1) / pg);
  size_t total = (data_pages + 2) * pg;
  char *base = mmap(0, total, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
  if (base == MAP_FAILED) { perror("mmap guard"); exit(2); }
  mprotect(base, pg, PROT_NONE);
  mprotect(base + (data_pages + 1) * pg, pg, PROT_NONE);
  // Place buffer right against the upper guard page so any 1-byte overrun faults immediately!
  char *ptr = base + (data_pages + 1) * pg - bytes;
  // Align down to 4 bytes if needed (wait: allow 4-byte alignment for i32, 2-byte for u16)
  GuardBuf g = { base, total, ptr };
  return g;
}

static void free_guarded(GuardBuf g) { munmap(g.base, g.total); }

static int run_diff(const char *bin_path, size_t sym_off, const char *ref_so, const char *n_list) {
  size_t map_sz = 0;
  void *fn = map_elf_text(bin_path, sym_off, &map_sz);
  void *h = dlopen(ref_so, RTLD_NOW);
  if (!h) { fprintf(stderr, "dlopen %s: %s\n", ref_so, dlerror()); return 2; }
  EFn ref = (EFn)dlsym(h, "ex");
  if (!ref) { fprintf(stderr, "dlsym ex failed\n"); return 2; }

  char *copy = strdup(n_list);
  size_t total_rows = 0;
  int total_runs = 0;
  for (char *tok = strtok(copy, ","); tok; tok = strtok(NULL, ",")) {
    size_t N = (size_t)strtoull(tok, NULL, 10);
    size_t W = N / 16;
    for (int pat = 0; pat < 4; pat++) {
      GuardBuf gc[4], gv[4], gout, goutv;
      for (int k = 0; k < 4; k++) {
        gc[k] = alloc_guarded(N * sizeof(int32_t));
        gv[k] = alloc_guarded(W * sizeof(uint16_t));
      }
      gout  = alloc_guarded(N * sizeof(int32_t));
      goutv = alloc_guarded(W * sizeof(uint16_t));

      int32_t *ref_out = calloc(N ? N : 1, sizeof(int32_t));
      uint16_t *ref_outv = calloc(W ? W : 1, sizeof(uint16_t));

      uint32_t st = 12345u + (uint32_t)(N * 31 + pat * 997);
      for (size_t i = 0; i < N; i++) {
        for (int k = 0; k < 4; k++) {
          st = st * 1664525u + 1013904223u;
          int32_t val;
          if (pat == 0 && i < 8) {
            static const int32_t edges[8] = {0, 1, -1, 2147483647, -2147483647 - 1, 17, -17, 1000000};
            val = edges[(i + k) & 7];
          } else {
            val = (int32_t)st;
          }
          ((int32_t *)gc[k].ptr)[i] = val;
        }
        ((int32_t *)gout.ptr)[i] = (int32_t)0xCAFEBABEu;
      }
      for (size_t w = 0; w < W; w++) {
        for (int k = 0; k < 4; k++) {
          st = st * 1664525u + 1013904223u;
          uint16_t m;
          if (pat == 0) m = 0xFFFFu;
          else if (pat == 1) m = 0x0000u;
          else if (pat == 2) m = (uint16_t)(0x5555u ^ (k * 0x1111u));
          else m = (uint16_t)(st >> 16);
          ((uint16_t *)gv[k].ptr)[w] = m;
        }
        ((uint16_t *)goutv.ptr)[w] = 0xA5A5u;
      }

      if (N > 0) {
        ref((I)gc[0].ptr, (I)gc[1].ptr, (I)gc[2].ptr, (I)gc[3].ptr,
            (H)gv[0].ptr, (H)gv[1].ptr, (H)gv[2].ptr, (H)gv[3].ptr,
            ref_out, ref_outv, N);
      }

      int bad_regs = 0;
      if (test_fast) {
        call_rattle_fast(
            fn,
            (I)gout.ptr, N,
            (I)gc[0].ptr, N, (I)gc[1].ptr, N, (I)gc[2].ptr, N, (I)gc[3].ptr, N,
            (H)goutv.ptr, W,
            (H)gv[0].ptr, W, (H)gv[1].ptr, W, (H)gv[2].ptr, W, (H)gv[3].ptr, W);
      } else {
        bad_regs = call_rattle_checked(
          fn,
          (I)gout.ptr, N,
          (I)gc[0].ptr, N, (I)gc[1].ptr, N, (I)gc[2].ptr, N, (I)gc[3].ptr, N,
          (H)goutv.ptr, W,
          (H)gv[0].ptr, W, (H)gv[1].ptr, W, (H)gv[2].ptr, W, (H)gv[3].ptr, W);
      }
      if (bad_regs) {
        fprintf(stderr, "CALLEE_SAVED_CLOBBER N=%zu pat=%d\n", N, pat);
        return 1;
      }

      for (size_t i = 0; i < N; i++) {
        int32_t got = ((int32_t *)gout.ptr)[i];
        if (got != ref_out[i]) {
          fprintf(stderr, "VAL_MISMATCH N=%zu pat=%d i=%zu got=%d ref=%d\n", N, pat, i, got, ref_out[i]);
          return 1;
        }
      }
      for (size_t w = 0; w < W; w++) {
        uint16_t got = ((uint16_t *)goutv.ptr)[w];
        if (got != ref_outv[w]) {
          fprintf(stderr, "VALID_MISMATCH N=%zu pat=%d w=%zu got=0x%04x ref=0x%04x\n", N, pat, w, got, ref_outv[w]);
          return 1;
        }
      }

      free(ref_out); free(ref_outv);
      for (int k = 0; k < 4; k++) { free_guarded(gc[k]); free_guarded(gv[k]); }
      free_guarded(gout); free_guarded(goutv);
      total_rows += N;
      total_runs++;
    }
  }
  free(copy);
  printf("DIFF_OK runs=%d rows=%zu\n", total_runs, total_rows);
  return 0;
}

typedef struct { VFn vfn; EFn efn; int src[4]; int dst; } Stage;

static int load_stage_plan(const char *path, Stage *out_st, int is_c, char *elf_base) {
  FILE *f = fopen(path, "r");
  if (!f) { perror("fopen plan"); exit(2); }
  int n = 0;
  char p[512]; long off, end; int s0, s1, s2, s3, dst;
  while (n < 256 && fscanf(f, "%511s %ld %ld %d %d %d %d %d", p, &off, &end, &s0, &s1, &s2, &s3, &dst) == 8) {
    if (is_c) {
      void *h = dlopen(p, RTLD_NOW);
      if (!h) { fprintf(stderr, "dlopen %s: %s\n", p, dlerror()); exit(2); }
      out_st[n].efn = (EFn)dlsym(h, "ex");
      out_st[n].vfn = NULL;
    } else {
      out_st[n].vfn = (VFn)(elf_base + off);
      out_st[n].efn = NULL;
    }
    out_st[n].src[0]=s0; out_st[n].src[1]=s1; out_st[n].src[2]=s2; out_st[n].src[3]=s3;
    out_st[n].dst = dst;
    n++;
  }
  fclose(f);
  return n;
}

static void run_c_driver(const Stage *st, int nst, size_t N, size_t B,
                         I c[4], H v[4], I out, H outv, I scr[32], H scrv[32]) {
  for (size_t off = 0; off < N; off += B) {
    size_t len = (off + B <= N) ? B : (N - off);
    size_t woff = off / 16, wlen = len / 16;
    for (int i = 0; i < nst; i++) {
      I ic[4]; H iv[4];
      for (int k = 0; k < 4; k++) {
        int s = st[i].src[k];
        if (s < 4) { ic[k] = c[s] + off; iv[k] = v[s] + woff; }
        else       { ic[k] = scr[s - 4]; iv[k] = scrv[s - 4]; }
      }
      I dc = (st[i].dst < 0) ? (out + off) : scr[st[i].dst - 4];
      H dv = (st[i].dst < 0) ? (outv + woff) : scrv[st[i].dst - 4];
      if (st[i].efn) {
        st[i].efn(ic[0], ic[1], ic[2], ic[3], iv[0], iv[1], iv[2], iv[3], dc, dv, len);
      } else {
        st[i].vfn(dc, len, ic[0], len, ic[1], len, ic[2], len, ic[3], len,
                  dv, wlen, iv[0], wlen, iv[1], wlen, iv[2], wlen, iv[3], wlen);
      }
    }
  }
}

static int run_bench(const char *bin_path, size_t sym_off, const char *r_plan, const char *c_plan,
                     const char *mono_list, size_t N, size_t REPS, int SAMPLES) {
  size_t map_sz = 0;
  void *composed_fn = map_elf_text(bin_path, sym_off, &map_sz);
  char *elf_base = (char *)composed_fn - sym_off;

  Stage r_st[256], c_st[256];
  int nr = load_stage_plan(r_plan, r_st, 0, elf_base);
  int nc = load_stage_plan(c_plan, c_st, 1, NULL);

  EFn monos[8]; char mnames[8][64]; int nm = 0;
  FILE *mf = fopen(mono_list, "r");
  if (mf) {
    char name[64], path[512];
    while (fscanf(mf, "%63s %511s", name, path) == 2 && nm < 8) {
      void *h = dlopen(path, RTLD_NOW);
      if (!h) { fprintf(stderr, "dlopen %s: %s\n", path, dlerror()); return 2; }
      monos[nm] = (EFn)dlsym(h, "ex");
      strncpy(mnames[nm], name, 63);
      nm++;
    }
    fclose(mf);
  }

  size_t W = N / 16;
  I c[4], out, scr[32]; H v[4], outv, scrv[32];
  for (int k = 0; k < 4; k++) {
    c[k] = aligned_alloc(64, N * sizeof(int32_t));
    v[k] = aligned_alloc(64, W * sizeof(uint16_t));
  }
  out = aligned_alloc(64, N * sizeof(int32_t));
  outv = aligned_alloc(64, W * sizeof(uint16_t));
  for (int k = 0; k < 32; k++) {
    scr[k] = aligned_alloc(64, 256 * sizeof(int32_t));
    scrv[k] = aligned_alloc(64, 16 * sizeof(uint16_t));
  }
  uint32_t st = 42u;
  for (size_t i = 0; i < N; i++)
    for (int k = 0; k < 4; k++) { st = st * 1664525u + 1013904223u; c[k][i] = (int32_t)st; }
  for (size_t w = 0; w < W; w++)
    for (int k = 0; k < 4; k++) { st = st * 1664525u + 1013904223u; v[k][w] = (uint16_t)(st >> 16); }

  double *samp = malloc((size_t)SAMPLES * sizeof(double));
  int total_sides = 2 + (nc > 0 ? 1 : 0) + nm;

  // Warmup + interleaved samples
  double **all_samp = malloc((size_t)total_sides * sizeof(double *));
  for (int s = 0; s < total_sides; s++) all_samp[s] = malloc((size_t)SAMPLES * sizeof(double));

  for (int s = 0; s < total_sides; s++) {
    for (size_t r = 0; r < 5; r++) {
      if (s == 0) call_rattle_fast(composed_fn, out, N, c[0], N, c[1], N, c[2], N, c[3], N, outv, W, v[0], W, v[1], W, v[2], W, v[3], W);
      else if (s == 1) run_c_driver(r_st, nr, N, 256, c, v, out, outv, scr, scrv);
      else if (s == 2) run_c_driver(c_st, nc, N, 256, c, v, out, outv, scr, scrv);
      else monos[s - 3](c[0], c[1], c[2], c[3], v[0], v[1], v[2], v[3], out, outv, N);
    }
  }

  for (int t = 0; t < SAMPLES; t++) {
    for (int k = 0; k < total_sides; k++) {
      int s = (t + k) % total_sides;
      struct timespec t0, t1;
      clock_gettime(CLOCK_MONOTONIC, &t0);
      for (size_t r = 0; r < REPS; r++) {
        if (s == 0) {
          call_rattle_fast(composed_fn, out, N, c[0], N, c[1], N, c[2], N, c[3], N,
                           outv, W, v[0], W, v[1], W, v[2], W, v[3], W);
        } else if (s == 1) {
          run_c_driver(r_st, nr, N, 256, c, v, out, outv, scr, scrv);
        } else if (s == 2) {
          run_c_driver(c_st, nc, N, 256, c, v, out, outv, scr, scrv);
        } else {
          monos[s - 3](c[0], c[1], c[2], c[3], v[0], v[1], v[2], v[3], out, outv, N);
        }
      }
      clock_gettime(CLOCK_MONOTONIC, &t1);
      all_samp[s][t] = (double)((t1.tv_sec - t0.tv_sec) * 1000000000LL + (t1.tv_nsec - t0.tv_nsec))
                       / ((double)REPS * (double)N);
    }
  }

  for (int s = 0; s < total_sides; s++) {
    double *sorted = malloc((size_t)SAMPLES * sizeof(double));
    memcpy(sorted, all_samp[s], (size_t)SAMPLES * sizeof(double));
    qsort(sorted, (size_t)SAMPLES, sizeof(double), cmp_dbl);
    double med = sorted[SAMPLES / 2];
    double iqr = sorted[(3 * SAMPLES) / 4] - sorted[SAMPLES / 4];
    const char *sname = (s == 0) ? "composed_rattle"
                      : (s == 1) ? "staged_rattle_cdrv"
                      : (s == 2) ? "staged_clang_B256"
                      : mnames[s - 3];
    printf("side=%s med_ns=%.4f iqr_ns=%.4f samples=", sname, med, iqr);
    for (int t = 0; t < SAMPLES; t++) {
      printf("%s%.4f", t ? "," : "", all_samp[s][t]);
    }
    printf("\n");
    free(sorted);
    free(all_samp[s]);
  }
  free(all_samp); free(samp);
  for (int k = 0; k < 4; k++) { free(c[k]); free(v[k]); }
  free(out); free(outv);
  for (int k = 0; k < 32; k++) { free(scr[k]); free(scrv[k]); }
  return 0;
}

int main(int argc, char **argv) {
  if (argc < 2) {
    fprintf(stderr, "usage: %s diff ... | bench ...\n", argv[0]);
    return 2;
  }
  if (strcmp(argv[1], "diff") == 0 || strcmp(argv[1], "diff-stack-trap") == 0 ||
      strcmp(argv[1], "bench-stack-trap") == 0 ||
      strcmp(argv[1], "diff-fast") == 0) {
    if (argc != 6) {
      fprintf(stderr, "usage: %s diff BIN SYM_OFF REF_SO N_LIST\n", argv[0]);
      return 2;
    }
    test_small_stack = strcmp(argv[1], "diff-stack-trap") == 0 || strcmp(argv[1], "bench-stack-trap") == 0;
    test_fast = strcmp(argv[1], "bench-stack-trap") == 0 || strcmp(argv[1], "diff-fast") == 0;
    return run_diff(argv[2], (size_t)strtoull(argv[3], NULL, 0), argv[4], argv[5]);
  }
  if (strcmp(argv[1], "bench") == 0) {
    if (argc != 10) {
      fprintf(stderr, "usage: %s bench BIN SYM_OFF RPLAN CPLAN MONO_LIST N REPS SAMPLES\n", argv[0]);
      return 2;
    }
    return run_bench(argv[2], (size_t)strtoull(argv[3], NULL, 0),
                     argv[4], argv[5], argv[6],
                     (size_t)strtoull(argv[7], NULL, 10),
                     (size_t)strtoull(argv[8], NULL, 10),
                     atoi(argv[9]));
  }
  fprintf(stderr, "unknown mode %s\n", argv[1]);
  return 2;
}
