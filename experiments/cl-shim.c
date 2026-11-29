/* Shim: Mali r20p0 driver is OpenCL 2.0, llama.cpp wants CL3.0 clCreateBufferWithProperties.
   With NULL properties it is exactly clCreateBuffer. */
typedef void* cl_mem; typedef void* cl_context; typedef unsigned long long cl_mem_flags;
typedef long long cl_int; typedef unsigned long long cl_properties;
extern cl_mem clCreateBuffer(cl_context, cl_mem_flags, unsigned long, void*, cl_int*);
cl_mem clCreateBufferWithProperties(cl_context ctx, const cl_properties* props,
                                    cl_mem_flags flags, unsigned long size,
                                    void* host, cl_int* err) {
    (void)props; /* driver ignores unknown props anyway; ggml passes NULL */
    return clCreateBuffer(ctx, flags, size, host, err);
}

/* vendor ICD loader only exports the KHR name; forward the core name to it */
typedef void* cl_kernel; typedef void* cl_device_id; typedef unsigned int cl_uint;
typedef unsigned int cl_kernel_sub_group_info;
extern cl_int clGetKernelSubGroupInfoKHR(cl_kernel, cl_device_id, cl_kernel_sub_group_info,
                                         unsigned long, const void*, unsigned long, void*, unsigned long*);
cl_int clGetKernelSubGroupInfo(cl_kernel k, cl_device_id d, cl_kernel_sub_group_info q,
                               unsigned long insz, const void* in, unsigned long outsz,
                               void* out, unsigned long* outszret) {
    return clGetKernelSubGroupInfoKHR(k, d, q, insz, in, outsz, out, outszret);
}
