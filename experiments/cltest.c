#include <stdio.h>
#include <dlfcn.h>
typedef int (*clGetPlatformIDs_t)(unsigned int, void**, unsigned int*);
int main() {
    void* h = dlopen("libOpenCL.so.1", RTLD_NOW);
    if (!h) { printf("dlopen fail: %s\n", dlerror()); return 1; }
    clGetPlatformIDs_t fn = (clGetPlatformIDs_t)dlsym(h, "clGetPlatformIDs");
    if (!fn) { printf("no clGetPlatformIDs\n"); return 1; }
    unsigned int n = 0;
    int r = fn(0, NULL, &n);
    printf("clGetPlatformIDs ret=%d platforms=%u\n", r, n);
    return 0;
}
