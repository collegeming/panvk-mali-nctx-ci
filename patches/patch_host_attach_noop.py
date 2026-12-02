#!/usr/bin/env python3
"""Accept an idempotent typed attach only for the currently borrowed list.

A successful attach lets the caller replace its previous iovec storage.
Returning success while retaining a different list leaves the renderer
with a stale borrow. A new list requires detaching the previous backing.
"""

from __future__ import annotations

import pathlib
import sys


def fail(message: str) -> "NoReturn":
    raise SystemExit(f"patch_host_attach_noop: {message}")


def sub_idem(text: str, old: str, new: str, what: str) -> str:
    if text.count(old) != 1:
        fail(f"anchor not unique: {what}")
    return text.replace(old, new, 1)


def main() -> None:
    if len(sys.argv) != 2:
        fail("usage: patch_host_attach_noop.py <virglrenderer-root>")
    path = pathlib.Path(sys.argv[1]) / "src/virgl_resource.c"
    text = path.read_text()

    text = sub_idem(
        text,
        """   if (res->iov) {
      fprintf(stderr,
              "ATTACH-DIAG: reject res=%u iov_count=%d existing=%d existing_count=%d ret=%d\\n",
              res->res_id, iov_count, res->iov != NULL, res->iov_count, EINVAL);
      return EINVAL;
   }""",
        """   if (res->iov) {
      /* The caller keeps this exact list alive after a successful retry. */
      if (res->pipe_resource && res->iov == iov && res->iov_count == iov_count) {
         fprintf(stderr,
                 "ATTACH-DIAG: noop res=%u iov_count=%d existing=%d existing_count=%d ret=0\\n",
                 res->res_id, iov_count, res->iov != NULL, res->iov_count);
         return 0;
      }
      fprintf(stderr,
              "ATTACH-DIAG: reject res=%u iov_count=%d existing=%d existing_count=%d ret=%d\\n",
              res->res_id, iov_count, res->iov != NULL, res->iov_count, EINVAL);
      return EINVAL;
   }""",
        "virgl_resource_attach_iov duplicate branch",
    )

    path.write_text(text)


if __name__ == "__main__":
    main()
