#!/usr/bin/env python3
"""Exercise the patched attach and detach functions with CPU-owned buffers."""

import pathlib
import subprocess
import sys
import tempfile


PRELUDE = r"""
#include <assert.h>
#include <errno.h>
#include <stdio.h>
#include <sys/uio.h>

struct pipe_resource {
   const struct iovec *iov;
   int count;
   int attaches;
};

struct virgl_resource {
   unsigned res_id;
   struct pipe_resource *pipe_resource;
   const struct iovec *iov;
   int iov_count;
};

static void
attach_iov(struct pipe_resource *pipe, const struct iovec *iov, int count, void *data)
{
   assert(data == NULL);
   pipe->iov = iov;
   pipe->count = count;
   pipe->attaches++;
}

static void
detach_iov(struct pipe_resource *pipe, void *data)
{
   assert(data == NULL);
   pipe->iov = NULL;
   pipe->count = 0;
}

static const struct {
   void (*attach_iov)(struct pipe_resource *, const struct iovec *, int, void *);
   void (*detach_iov)(struct pipe_resource *, void *);
   void *data;
} pipe_callbacks = { attach_iov, detach_iov, NULL };
"""

TEST = r"""
int main(void)
{
   char pixels[8] = { 0 };
   const struct iovec first[] = { { pixels, 4 }, { pixels + 4, 4 } };
   const struct iovec second[] = { { pixels, 8 } };
   struct pipe_resource pipe = { 0 };
   struct virgl_resource typed = { .res_id = 1, .pipe_resource = &pipe };
   struct virgl_resource blob = { .res_id = 2 };

   assert(virgl_resource_attach_iov(&typed, first, 2) == 0);
   assert(virgl_resource_attach_iov(&typed, first, 2) == 0);
   assert(virgl_resource_attach_iov(&typed, second, 1) == EINVAL);
   assert(virgl_resource_attach_iov(&typed, first, 1) == EINVAL);
   assert(typed.iov == first && typed.iov_count == 2);
   assert(pipe.iov == first && pipe.count == 2 && pipe.attaches == 1);

   virgl_resource_detach_iov(&typed);
   assert(typed.iov == NULL && typed.iov_count == 0);
   assert(pipe.iov == NULL && pipe.count == 0);
   assert(virgl_resource_attach_iov(&typed, second, 1) == 0);
   assert(typed.iov == second && typed.iov_count == 1);
   assert(pipe.iov == second && pipe.count == 1 && pipe.attaches == 2);

   assert(virgl_resource_attach_iov(&blob, first, 2) == 0);
   assert(virgl_resource_attach_iov(&blob, first, 2) == EINVAL);
   assert(blob.iov == first && blob.iov_count == 2);
   puts("attach ownership: PASS");
   return 0;
}
"""


def main() -> None:
    source = pathlib.Path(sys.argv[1]).read_text(encoding="utf-8")
    start = "\nint\nvirgl_resource_attach_iov("
    end = "\nenum virgl_resource_fd_type\nvirgl_resource_export_fd("
    if source.count(start) != 1 or source.count(end) != 1:
        raise SystemExit("attach ownership: expected unique source anchors")
    functions = source[source.index(start):source.index(end)]
    if "virgl_resource_detach_iov(" not in functions:
        raise SystemExit("attach ownership: detach function missing from fixture")

    with tempfile.TemporaryDirectory() as work:
        fixture = pathlib.Path(work) / "test_host_attach_ownership.c"
        binary = pathlib.Path(work) / "test_host_attach_ownership"
        fixture.write_text(PRELUDE + functions + TEST, encoding="utf-8")
        subprocess.run(["cc", "-std=c11", "-Wall", "-Wextra", "-Werror",
                        str(fixture), "-o", str(binary)], check=True)
        subprocess.run([str(binary)], check=True)


if __name__ == "__main__":
    main()
