/* Copy baseline for EXP-008: read the input file fully and write the same
 * bytes to the output file (raw byte read+write, no evaluation).
 * Build: gcc -O3 -march=native -o copy_baseline copy_baseline.c
 */
#include <stdio.h>
#include <stdlib.h>

int main(int argc, char **argv) {
    if (argc != 3) {
        return 2;
    }
    FILE *in = fopen(argv[1], "rb");
    if (!in) {
        return 3;
    }
    if (fseek(in, 0, SEEK_END) != 0) {
        return 3;
    }
    long size = ftell(in);
    rewind(in);
    char *buf = malloc((size_t)size);
    if (!buf || fread(buf, 1, (size_t)size, in) != (size_t)size) {
        return 3;
    }
    fclose(in);
    FILE *out = fopen(argv[2], "wb");
    if (!out) {
        return 3;
    }
    if (fwrite(buf, 1, (size_t)size, out) != (size_t)size) {
        return 3;
    }
    fclose(out);
    free(buf);
    return 0;
}
