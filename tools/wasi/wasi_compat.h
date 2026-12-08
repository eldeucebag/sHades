/* WASI compatibility shims for building QuickJS.
 *
 * quickjs.c uses malloc_usable_size() when HAVE_MALLOC_USABLE_SIZE is
 * defined; WASI's libc has no such function. This header is force-included
 * (-include wasi_compat.h) so the declaration is visible to quickjs.c.
 */
#ifndef WASI_COMPAT_H
#define WASI_COMPAT_H

#if defined(__wasi__)
#include <stddef.h>
size_t malloc_usable_size(void *ptr);
#endif

#endif
