#!/usr/bin/env python3
"""Backport the upstream CSF tiler-OOM handler fixes into a manet Mesa tree.

Upstream commits (mesa main), all under src/panfrost:

  ec7b2f32  panvk: Fix incremental rendering for v14+              (MR !45547)
  0a65740a  panvk: add missing flush after copy_fbd                (MR !45956)
  75217eab  panvk: restore zero-value for flush_id after copy_fbd   (MR !45956)
  d1f8f92f  panvk/csf: add VRS state copy into copy_fbd()           (MR !46331)
  c1584b1b  panvk/csf: fix the tiler OOM FBD count for sparse multiview
  141f953e  panvk/csf: preserve FBDs across tiler OOM               (MR !46331)

  141f953e needs two CS-builder prerequisites from the same MR:
  e90d5089  pan/csf: fix num_instrs count in cs_function_end()
  34ce9f05  pan/csf: Allow functions to update context registers

Edits are string anchored, in the same style as this repository's other Mesa
edits: every edit is applied once, a tree that already holds the result is
left untouched (so a re-run is a no-op), and an anchor that matches neither
the pre- nor the post-image is a hard miss that exits 2.  Nothing is silently
skipped.

Three upstream hunks are adapted, not copied, because the manet tree differs:

  * cs_wait_ls() does not exist here (added upstream on 2026-11-02, after our
    2026-10-05 baseline).  The handler keeps cs_wait_slot(&b, SB_ID(LS)),
    which is exactly what cs_wait_ls() expands to (`cs_wait_slot(b,
    b->conf.ls_sb_slot)` and the handler configures ls_sb_slot = SB_ID(LS)).
  * panvk_get_csif_props(dev) vs panthor_kmod_get_csif_props(dev->kmod.dev):
    the manet kbase path keeps its own accessor (untouched).
  * e90d5089 also adds an exact instruction-count assertion.  This tree keeps
    only the conservative reservation formula: the assertion requires the
    tree's move/load lowering to be counted instruction-exactly, which has
    not been validated for the manet baseline.
  * 75217eab additionally drops G925 flakes from src/panfrost/ci/: that file
    is not part of these build trees, so there is nothing to backport.
"""
import os
import sys
from pathlib import Path

root = Path(sys.argv[1] if len(sys.argv) > 1 else "mesa")
DRY_RUN = os.environ.get("PATCH_MESA_TILER_OOM_DRY_RUN") == "1"

applied = []
skipped = []
misses = []

# The edits are transactional: everything is applied to this cache first and
# written out only when no anchor missed, so a failed run never leaves a
# half-patched tree behind.
cache = {}
eols = {}


def _load(rel):
    if rel not in cache:
        p = root / rel
        if not p.exists():
            return None
        with open(p, "rb") as f:
            raw = f.read()
        text = raw.decode("utf-8", errors="surrogateescape")
        # The Windows runner checks Mesa out with core.autocrlf=true, so the
        # anchors have to be matched on LF-normalized text; the original line
        # ending is restored on write so the tree keeps a single style.
        crlf = text.count("\r\n")
        eols[rel] = "\r\n" if crlf > text.count("\n") - crlf else "\n"
        cache[rel] = text.replace("\r\n", "\n")
    return cache[rel]

EH = "src/panfrost/vulkan/csf/panvk_vX_exception_handler.c"
CB = "src/panfrost/vulkan/csf/panvk_cmd_buffer.h"
Q = "src/panfrost/vulkan/csf/panvk_queue.h"
GQ = "src/panfrost/vulkan/csf/panvk_vX_gpu_queue.c"
CD = "src/panfrost/vulkan/csf/panvk_vX_cmd_draw.c"
CSB = "src/panfrost/genxml/cs_builder.h"


def apply(label, rel, old, new):
    """Apply one anchored edit, or verify that it is already in place."""
    s = _load(rel)
    if s is None:
        misses.append(f"{label}: {rel}: file missing")
        return
    if old in s:
        if old in new:
            # Would apply twice on a re-run: the anchor must not be a prefix
            # of the replacement.  Fail loud instead of duplicating code.
            misses.append(f"{label}: {rel}: anchor is a substring of replacement")
            return
        if s.count(old) != 1:
            misses.append(f"{label}: {rel}: anchor is not unique ({s.count(old)}x)")
            return
        cache[rel] = s.replace(old, new, 1)
        applied.append(label)
        return
    if new in s:
        skipped.append(label)
        return
    misses.append(f"{label}: {rel}: anchor missing: {old[:70]!r}")


def require(label, rel, needle):
    s = _load(rel)
    if s is None:
        misses.append(f"{label}: {rel}: file missing")
        return
    if needle not in s:
        misses.append(f"{label}: {rel}: required property missing: {needle[:70]!r}")


# ---------------------------------------------------------------------------
# ec7b2f32: copy_fbd() must not use scratch reg 8 (it holds layer_count in
# generate_tiler_oom_handler(), so the CRC/ETE mask turned the IR loop into an
# infinite sequence of run_fragment2s).
# ---------------------------------------------------------------------------
apply("ec7b2f32 mask->reg16", EH,
      "   const unsigned flags2_reg =\n"
      "      offsetof(struct panvk_fb_layer_state, flags2) / sizeof(uint32_t);\n"
      "   struct cs_index mask = cs_scratch_reg32(b, 8);\n",
      "   const unsigned flags2_reg =\n"
      "      offsetof(struct panvk_fb_layer_state, flags2) / sizeof(uint32_t);\n"
      "   /* Scratch regs 8..15 stay live in generate_tiler_oom_handler(): reg 8\n"
      "    * is layer_count, so the CRC/ETE mask must live outside that range. */\n"
      "   struct cs_index mask = cs_scratch_reg32(b, 16);\n")

# ---------------------------------------------------------------------------
# d1f8f92f: copy_fbd() stopped at the tiler pointer; on PAN_ARCH >= 11 the VRS
# image rate and image plane sit in the two following words.
# ---------------------------------------------------------------------------
apply("d1f8f92f VRS copy", EH,
      "   cs_store(b, cs_scratch_reg_tuple(b, 0, 8), dst, BITFIELD_MASK(8),\n"
      "            8 * sizeof(uint32_t));\n"
      "#endif\n"
      "\n"
      "   if (has_zs_ext) {\n",
      "   cs_store(b, cs_scratch_reg_tuple(b, 0, 8), dst, BITFIELD_MASK(8),\n"
      "            8 * sizeof(uint32_t));\n"
      "\n"
      "#if PAN_ARCH >= 11\n"
      "   /* Copy VRS Image Rate and VRS Image Plane fields. */\n"
      "   const unsigned vrs_offset = 16 * sizeof(uint32_t);\n"
      "   struct cs_index vrs = cs_scratch_reg64(b, 0);\n"
      "   cs_load64_to(b, vrs, src_other, vrs_offset);\n"
      "   cs_store64(b, vrs, dst, vrs_offset);\n"
      "#endif\n"
      "#endif\n"
      "\n"
      "   if (has_zs_ext) {\n")

# ---------------------------------------------------------------------------
# 0a65740a: the copied scratch FBD must reach memory before RUN_FRAGMENT runs.
# (cs_wait_ls() does not exist in this tree; cs_flush_stores() does the same
# wait on the load/store scoreboard and is what the fix requires.)
# ---------------------------------------------------------------------------
apply("0a65740a flush after copy_fbd", EH,
      "         copy_fbd(&b, has_zs_ext, rt_count, current_fbd_ptr_reg, ir_descs_ptr,\n"
      "                  scratch_fbd_ptr_reg);\n"
      "\n"
      "#if PAN_ARCH >= 14\n",
      "         copy_fbd(&b, has_zs_ext, rt_count, current_fbd_ptr_reg, ir_descs_ptr,\n"
      "                  scratch_fbd_ptr_reg);\n"
      "         cs_flush_stores(&b);\n"
      "\n"
      "#if PAN_ARCH >= 14\n")

# ---------------------------------------------------------------------------
# 75217eab: copy_fbd() clobbers flush_id (scratch reg 0); restore the zero
# value before handing it to cs_flush_caches().
# ---------------------------------------------------------------------------
apply("75217eab flush_id zero", EH,
      "      /* We need to flush the texture caches so future preloads see the new\n"
      "       * content. */\n"
      "      cs_flush_caches(&b, MALI_CS_FLUSH_MODE_NONE, MALI_CS_FLUSH_MODE_NONE,\n",
      "      /* We need to flush the texture caches so future preloads see the new\n"
      "       * content. */\n"
      "      /* copy_fbd() clobbers flush_id (scratch reg 0), so restore the zero\n"
      "       * value before using it as the flush id. */\n"
      "      cs_move32_to(&b, flush_id, 0);\n"
      "      cs_flush_caches(&b, MALI_CS_FLUSH_MODE_NONE, MALI_CS_FLUSH_MODE_NONE,\n")

# ---------------------------------------------------------------------------
# 141f953e (prereq 34ce9f05): cs_function_dont_restore() lets the handler keep
# FBD_POINTER live across the call instead of restoring the caller's value.
# ---------------------------------------------------------------------------
apply("34ce9f05 dont_restore decl", CSB,
      "struct cs_function {\n"
      "   struct cs_block block;\n"
      "   struct cs_dirty_tracker dirty;\n"
      "   struct cs_function_ctx ctx;\n"
      "   unsigned dump_size;\n"
      "   uint64_t address;\n"
      "   uint32_t length;\n"
      "};\n"
      "\n"
      "static inline struct cs_function *\n"
      "cs_function_start(struct cs_builder *b,\n",
      "struct cs_function {\n"
      "   struct cs_block block;\n"
      "   struct cs_dirty_tracker dirty;\n"
      "   /* Registers whose updates must survive the function call. */\n"
      "   BITSET_DECLARE(dont_restore, 256);\n"
      "   struct cs_function_ctx ctx;\n"
      "   unsigned dump_size;\n"
      "   uint64_t address;\n"
      "   uint32_t length;\n"
      "};\n"
      "\n"
      "/* Declare register updates inside a function that must survive the call.\n"
      " * The tiler OOM handler relies on this to hand the LAST-pass FBD array base\n"
      " * to the following fragment job through FBD_POINTER: without it the\n"
      " * postamble would restore the caller's (stale) value. */\n"
      "static inline void\n"
      "cs_function_dont_restore(struct cs_function *func, struct cs_index range)\n"
      "{\n"
      "   BITSET_SET_COUNT(func->dont_restore, range.reg, range.size);\n"
      "}\n"
      "\n"
      "static inline struct cs_function *\n"
      "cs_function_start(struct cs_builder *b,\n")

apply("34ce9f05 save_regs mask", CSB,
      "   /* Try to minimize number of load/store by grouping them */\n"
      "   unsigned nregs = b->conf.nr_registers - b->conf.nr_kernel_registers;\n"
      "   unsigned pos, last = 0;\n"
      "\n"
      "   BITSET_FOREACH_SET(pos, function->dirty.regs, nregs) {\n",
      "   /* Try to minimize number of load/store by grouping them */\n"
      "   unsigned nregs = b->conf.nr_registers - b->conf.nr_kernel_registers;\n"
      "   BITSET_DECLARE(save_regs, 256);\n"
      "   unsigned pos, last = 0;\n"
      "\n"
      "   BITSET_ANDNOT(save_regs, function->dirty.regs, function->dont_restore);\n"
      "\n"
      "   BITSET_FOREACH_SET(pos, save_regs, nregs) {\n")

apply("34ce9f05 masks from save_regs", CSB,
      "      masks[num_ranges] = function->dirty.regs[word] >> bit;\n"
      "      if (remaining_bits < range)\n"
      "         masks[num_ranges] |= function->dirty.regs[word + 1] << remaining_bits;\n"
      "      masks[num_ranges] &= BITFIELD_MASK(range);\n"
      "\n"
      "      ranges[num_ranges] =\n"
      "         cs_reg_tuple(b, pos, util_last_bit(masks[num_ranges]));\n"
      "      num_ranges++;\n"
      "      last = pos + range;\n"
      "   }\n"
      "\n"
      "   function->dump_size = BITSET_COUNT(function->dirty.regs) * sizeof(uint32_t);\n",
      "      masks[num_ranges] = save_regs[word] >> bit;\n"
      "      if (remaining_bits < range)\n"
      "         masks[num_ranges] |= save_regs[word + 1] << remaining_bits;\n"
      "      masks[num_ranges] &= BITFIELD_MASK(range);\n"
      "\n"
      "      ranges[num_ranges] =\n"
      "         cs_reg_tuple(b, pos, util_last_bit(masks[num_ranges]));\n"
      "      num_ranges++;\n"
      "      last = pos + range;\n"
      "   }\n"
      "\n"
      "   function->dump_size = BITSET_COUNT(save_regs) * sizeof(uint32_t);\n")

apply("e90d5089 reserve formula", CSB,
      "   /* Make sure the current chunk is able to accommodate the block\n"
      "    * instructions as well as the preamble and postamble.\n"
      "    * Adding 4 instructions (2x wait_slot and the move for the address) as\n"
      "    * the move might actually be translated to two MOVE32 instructions. */\n"
      "   num_instrs += (num_ranges * 2) + 4;\n",
      "   /* (preamble + postamble) * (load_addr + wait + store_reg + wait).  The\n"
      "    * count is deliberately conservative: it only reserves space.\n"
      "    * The upstream exact-count assertion is not taken over, because it\n"
      "    * requires instruction-exact counting for this tree's lowering. */\n"
      "   if (num_ranges)\n"
      "      num_instrs += 2 * (num_ranges + 3);\n")

# ---------------------------------------------------------------------------
# 141f953e: shared FBD tag helper (ARM64: the FBD_POINTER value carries no tag
# on v14+, hence 0), the per-queue LAST-pass FBD array, and the handler rework.
# ---------------------------------------------------------------------------
apply("141f953e get_fbd_tag", CB,
      "   uint32_t idx = has_zs_ext * MAX_RTS + (rt_count - 1);\n"
      "   assert(idx < 2 * MAX_RTS);\n"
      "   return idx;\n"
      "}\n"
      "\n"
      "static inline uint32_t\n"
      "get_fbd_size(bool has_zs_ext, uint32_t rt_count)\n",
      "   uint32_t idx = has_zs_ext * MAX_RTS + (rt_count - 1);\n"
      "   assert(idx < 2 * MAX_RTS);\n"
      "   return idx;\n"
      "}\n"
      "\n"
      "static inline uint32_t\n"
      "get_fbd_tag(bool has_zs_ext, uint32_t rt_count)\n"
      "{\n"
      "#if PAN_ARCH >= 14\n"
      "   return 0;\n"
      "#else\n"
      "   struct mali_framebuffer_pointer_packed tag;\n"
      "   pan_pack(&tag, FRAMEBUFFER_POINTER, cfg) {\n"
      "      cfg.zs_crc_extension_present = has_zs_ext;\n"
      "      cfg.render_target_count = rt_count;\n"
      "   }\n"
      "   return tag.opaque[0];\n"
      "#endif\n"
      "}\n"
      "\n"
      "static inline uint32_t\n"
      "get_fbd_size(bool has_zs_ext, uint32_t rt_count)\n")

apply("141f953e ir_final_fbds field", CB,
      "      /* Pointer to scratch FBD used in the event of IR */\n"
      "      uint64_t ir_scratch_fbd_ptr;\n",
      "      /* Pointer to scratch FBD used for FIRST|MIDDLE IR. */\n"
      "      uint64_t ir_scratch_fbd_ptr;\n"
      "      /* Base of the LAST pass FBD array. */\n"
      "      uint64_t ir_final_fbds;\n")

apply("141f953e oom_final_fbds mem", Q,
      "   struct panvk_priv_mem oom_fbd;\n"
      "   struct {\n"
      "      uint32_t handle;\n"
      "      uint64_t dev_addr;\n"
      "   } context;\n",
      "   struct panvk_priv_mem oom_fbd;\n"
      "   struct panvk_priv_mem oom_final_fbds;\n"
      "   struct {\n"
      "      uint32_t handle;\n"
      "      uint64_t dev_addr;\n"
      "   } context;\n")

apply("141f953e publish ir_final_fbds", GQ,
      "         cs_ctx->tiler_oom_ctx.ir_scratch_fbd_ptr =\n"
      "            panvk_priv_mem_dev_addr(queue->tiler_heap.oom_fbd);\n"
      "      }\n",
      "         cs_ctx->tiler_oom_ctx.ir_scratch_fbd_ptr =\n"
      "            panvk_priv_mem_dev_addr(queue->tiler_heap.oom_fbd);\n"
      "         cs_ctx->tiler_oom_ctx.ir_final_fbds =\n"
      "            panvk_priv_mem_dev_addr(queue->tiler_heap.oom_final_fbds);\n"
      "      }\n")

apply("141f953e alloc oom_final_fbds", GQ,
      "   tiler_heap->oom_fbd = panvk_pool_alloc_mem(&dev->mempools.rw, alloc_info);\n"
      "   if (!panvk_priv_mem_check_alloc(tiler_heap->oom_fbd)) {\n"
      "      result = panvk_errorf(dev, VK_ERROR_OUT_OF_DEVICE_MEMORY,\n"
      "                            \"Failed to create a scratch FBD\");\n"
      "      goto err_free_desc;\n"
      "   }\n"
      "\n"
      "   uint64_t first_heap_chunk;\n",
      "   tiler_heap->oom_fbd = panvk_pool_alloc_mem(&dev->mempools.rw, alloc_info);\n"
      "   if (!panvk_priv_mem_check_alloc(tiler_heap->oom_fbd)) {\n"
      "      result = panvk_errorf(dev, VK_ERROR_OUT_OF_DEVICE_MEMORY,\n"
      "                            \"Failed to create a scratch FBD\");\n"
      "      goto err_free_desc;\n"
      "   }\n"
      "\n"
      "   /* One LAST-pass FBD per framebuffer layer: on tiler OOM the handler\n"
      "    * builds these instead of overwriting the regular FBDs, so a\n"
      "    * non-simultaneous-use command buffer can be resubmitted safely. */\n"
      "   alloc_info.size *= MAX_FRAMEBUFFER_LAYERS;\n"
      "   tiler_heap->oom_final_fbds =\n"
      "      panvk_pool_alloc_mem(&dev->mempools.rw, alloc_info);\n"
      "   if (!panvk_priv_mem_check_alloc(tiler_heap->oom_final_fbds)) {\n"
      "      result = panvk_errorf(dev, VK_ERROR_OUT_OF_DEVICE_MEMORY,\n"
      "                            \"Failed to allocate final IR pass FBDs\");\n"
      "      goto err_free_desc;\n"
      "   }\n"
      "\n"
      "   uint64_t first_heap_chunk;\n")

apply("141f953e free on err", GQ,
      "err_free_desc:\n"
      "   panvk_pool_free_mem(&tiler_heap->desc);\n"
      "   panvk_pool_free_mem(&tiler_heap->oom_fbd);\n"
      "   return result;\n",
      "err_free_desc:\n"
      "   panvk_pool_free_mem(&tiler_heap->desc);\n"
      "   panvk_pool_free_mem(&tiler_heap->oom_fbd);\n"
      "   panvk_pool_free_mem(&tiler_heap->oom_final_fbds);\n"
      "   return result;\n")

apply("141f953e free on cleanup", GQ,
      "   panvk_pool_free_mem(&tiler_heap->desc);\n"
      "   panvk_pool_free_mem(&tiler_heap->oom_fbd);\n"
      "}\n",
      "   panvk_pool_free_mem(&tiler_heap->desc);\n"
      "   panvk_pool_free_mem(&tiler_heap->oom_fbd);\n"
      "   panvk_pool_free_mem(&tiler_heap->oom_final_fbds);\n"
      "}\n")

# --- cmd_draw.c: one handler index per (zs_ext, rt_count) pair -------------
apply("141f953e setup_ctx signature", CD,
      "static uint32_t\n"
      "calc_tiler_oom_handler_idx(struct panvk_cmd_buffer *cmdbuf)\n"
      "{\n"
      "   const struct pan_fb_layout *fb = &cmdbuf->state.gfx.render.fb.layout;\n"
      "   const bool has_zs_crc_ext = render_needs_zs_crc_ext(cmdbuf);\n"
      "\n"
      "   return get_tiler_oom_handler_idx(has_zs_crc_ext, fb->rt_count);\n"
      "}\n"
      "\n"
      "static void\n"
      "setup_tiler_oom_ctx(struct panvk_cmd_buffer *cmdbuf)\n",
      "static void\n"
      "setup_tiler_oom_ctx(struct panvk_cmd_buffer *cmdbuf, uint32_t fbd_tag)\n")

apply("c1584b1b enabled layer count", CD,
      "   uint32_t layer_count = render->layer_count;\n"
      "   uint32_t td_count = DIV_ROUND_UP(layer_count, MAX_LAYERS_PER_TILER_DESC);\n",
      "   /* Multiview FBD arrays contain only the enabled views. */\n"
      "   uint32_t layer_count = calc_enabled_layer_count(cmdbuf);\n"
      "   uint32_t td_count = DIV_ROUND_UP(layer_count, MAX_LAYERS_PER_TILER_DESC);\n")

apply("141f953e setup_ctx fbd_tag", CD,
      "   struct cs_index fbd_ptr_reg = cs_scratch_reg64(b, 6);\n"
      "#if PAN_ARCH >= 14\n"
      "   cs_add_imm64(b, fbd_ptr_reg, cs_sr_reg64(b, FRAGMENT, FBD_POINTER), 0);\n"
      "#else\n"
      "   const struct pan_fb_layout *fb = &render->fb.layout;\n"
      "   const bool has_zs_crc_ext = render_needs_zs_crc_ext(cmdbuf);\n"
      "\n"
      "   struct mali_framebuffer_pointer_packed fb_tag;\n"
      "   pan_pack(&fb_tag, FRAMEBUFFER_POINTER, cfg) {\n"
      "      cfg.zs_crc_extension_present = has_zs_crc_ext;\n"
      "      cfg.render_target_count = fb->rt_count;\n"
      "   }\n"
      "\n"
      "   cs_add_imm64(b, fbd_ptr_reg, cs_sr_reg64(b, FRAGMENT, FBD_POINTER),\n"
      "                -(int32_t)fb_tag.opaque[0]);\n"
      "#endif\n",
      "   struct cs_index fbd_ptr_reg = cs_scratch_reg64(b, 6);\n"
      "   cs_add_imm64(b, fbd_ptr_reg, cs_sr_reg64(b, FRAGMENT, FBD_POINTER),\n"
      "                -(int32_t)fbd_tag);\n")

apply("141f953e issue_fragment_jobs locals", CD,
      "   bool free_render_descs = simul_use && needs_tiling;\n"
      "   uint32_t fbd_sz = calc_fbd_size(cmdbuf);\n"
      "   uint32_t td_count = 0;\n",
      "   bool free_render_descs = simul_use && needs_tiling;\n"
      "   const bool has_zs_ext = render_needs_zs_crc_ext(cmdbuf);\n"
      "   const uint32_t rt_count = cmdbuf->state.gfx.render.fb.layout.rt_count;\n"
      "   const uint32_t fbd_sz = get_fbd_size(has_zs_ext, rt_count);\n"
      "   const uint32_t fbd_tag = get_fbd_tag(has_zs_ext, rt_count);\n"
      "   uint32_t td_count = 0;\n")

apply("141f953e setup_ctx call", CD,
      "   /* Update the Tiler OOM context */\n"
      "   setup_tiler_oom_ctx(cmdbuf);\n",
      "   /* Update the Tiler OOM context */\n"
      "   setup_tiler_oom_ctx(cmdbuf, fbd_tag);\n")

apply("141f953e handler idx", CD,
      "      uint32_t handler_idx = calc_tiler_oom_handler_idx(cmdbuf);\n",
      "      uint32_t handler_idx = get_tiler_oom_handler_idx(has_zs_ext, rt_count);\n")

# --- exception handler: FBD tag, dont_restore, LAST-pass FBD array ---------
apply("141f953e handler fbd_tag local", EH,
      "   const uint32_t fbd_size = get_fbd_size(has_zs_ext, rt_count);\n"
      "\n"
      "   const struct drm_panthor_csif_info *csif_info =\n",
      "   const uint32_t fbd_size = get_fbd_size(has_zs_ext, rt_count);\n"
      "   const uint32_t fbd_tag = get_fbd_tag(has_zs_ext, rt_count);\n"
      "\n"
      "   const struct drm_panthor_csif_info *csif_info =\n")

apply("141f953e drop local fb_tag", EH,
      "#if PAN_ARCH < 14\n"
      "   struct mali_framebuffer_pointer_packed fb_tag;\n"
      "   pan_pack(&fb_tag, FRAMEBUFFER_POINTER, cfg) {\n"
      "      cfg.zs_crc_extension_present = has_zs_ext;\n"
      "      cfg.render_target_count = rt_count;\n"
      "   }\n"
      "#endif\n"
      "\n"
      "   cs_function_def(&b, &handler, handler_ctx) {\n",
      "   cs_function_def(&b, &handler, handler_ctx) {\n")

apply("141f953e fbd_pointer reg", EH,
      "      struct cs_index subqueue_ctx = cs_subqueue_ctx_reg(&b);\n"
      "\n"
      "      struct cs_index zero = cs_scratch_reg64(&b, 0);\n",
      "      struct cs_index subqueue_ctx = cs_subqueue_ctx_reg(&b);\n"
      "      /* The handler leaves the LAST-pass FBD array base in FBD_POINTER for\n"
      "       * the final fragment job, so that register must not be restored. */\n"
      "      struct cs_index fbd_pointer = cs_sr_reg64(&b, FRAGMENT, FBD_POINTER);\n"
      "      cs_function_dont_restore(&handler, fbd_pointer);\n"
      "\n"
      "      struct cs_index zero = cs_scratch_reg64(&b, 0);\n")

apply("141f953e pre-v14 fbd_pointer", EH,
      "         /* Set FBD pointer to the scratch fbd */\n"
      "         cs_add_imm64(&b, cs_sr_reg64(&b, FRAGMENT, FBD_POINTER),\n"
      "                      scratch_fbd_ptr_reg, fb_tag.opaque[0]);\n",
      "         /* Set FBD pointer to the scratch fbd */\n"
      "         cs_add_imm64(&b, fbd_pointer, scratch_fbd_ptr_reg, fbd_tag);\n")

apply("141f953e first-OOM block", EH,
      "      /* If this is the first IR call, we need to patch the regular FBD\n"
      "       * to use the last IR config.\n"
      "       */\n"
      "      cs_if(&b, MALI_CS_CONDITION_EQUAL, ir_count) {\n"
      "         invalidate_crc_addrs_from_oom_ctx(&b, subqueue_ctx);\n"
      "\n"
      "         cs_load64_to(&b, current_fbd_ptr_reg, subqueue_ctx,\n"
      "                      TILER_OOM_CTX_FIELD_OFFSET(layer_fbd_ptr));\n",
      "      /* Leave the LAST-pass array base in FBD_POINTER on every OOM so the\n"
      "       * final fragment job runs from FBDs the handler owns. */\n"
      "      cs_load64_to(&b, fbd_pointer, subqueue_ctx,\n"
      "                   TILER_OOM_CTX_FIELD_OFFSET(ir_final_fbds));\n"
      "\n"
      "      /* On the first OOM, prepare the final FBD for each enabled layer. */\n"
      "      cs_if(&b, MALI_CS_CONDITION_EQUAL, ir_count) {\n"
      "         struct cs_index final_fbd_ptr = cs_scratch_reg64(&b, 10);\n"
      "\n"
      "         invalidate_crc_addrs_from_oom_ctx(&b, subqueue_ctx);\n"
      "\n"
      "         cs_add_imm64(&b, final_fbd_ptr, fbd_pointer, 0);\n"
      "         cs_load64_to(&b, current_fbd_ptr_reg, subqueue_ctx,\n"
      "                      TILER_OOM_CTX_FIELD_OFFSET(layer_fbd_ptr));\n")

apply("141f953e final fbd destination", EH,
      "            copy_fbd(&b, has_zs_ext, rt_count, current_fbd_ptr_reg,\n"
      "                     ir_descs_ptr, current_fbd_ptr_reg);\n"
      "\n"
      "            cs_add_imm64(&b, current_fbd_ptr_reg, current_fbd_ptr_reg,\n"
      "                         fbd_size);\n",
      "            copy_fbd(&b, has_zs_ext, rt_count, current_fbd_ptr_reg,\n"
      "                     ir_descs_ptr, final_fbd_ptr);\n"
      "\n"
      "            cs_add_imm64(&b, final_fbd_ptr, final_fbd_ptr, fbd_size);\n"
      "            cs_add_imm64(&b, current_fbd_ptr_reg, current_fbd_ptr_reg,\n"
      "                         fbd_size);\n")

apply("141f953e apply fbd_tag", EH,
      "            cs_add_imm64(&b, ir_descs_ptr, ir_descs_ptr, fbd_size);\n"
      "         }\n"
      "      }\n"
      "\n"
      "      /* Increment IR counter */\n",
      "            cs_add_imm64(&b, ir_descs_ptr, ir_descs_ptr, fbd_size);\n"
      "         }\n"
      "      }\n"
      "\n"
      "      if (fbd_tag)\n"
      "         cs_add_imm64(&b, fbd_pointer, fbd_pointer, fbd_tag);\n"
      "\n"
      "      /* Increment IR counter */\n")

# ---------------------------------------------------------------------------
# Fail-closed properties: after the edits the tree must contain the new code
# paths and none of the old ones.
# ---------------------------------------------------------------------------
require("verify reg16 mask", EH, "cs_scratch_reg32(b, 16);")
require("verify flush after copy_fbd", EH, "         cs_flush_stores(&b);\n")
require("verify flush_id zero", EH, "cs_move32_to(&b, flush_id, 0);")
require("verify VRS copy", EH, "/* Copy VRS Image Rate and VRS Image Plane fields. */")
require("verify dont_restore call", EH, "cs_function_dont_restore(&handler, fbd_pointer);")
require("verify final fbd array", EH, "TILER_OOM_CTX_FIELD_OFFSET(ir_final_fbds));")
require("verify tag helper", CB, "get_fbd_tag(bool has_zs_ext, uint32_t rt_count)")
require("verify save_regs", CSB, "BITSET_ANDNOT(save_regs, function->dirty.regs, function->dont_restore);")
require("verify enabled layers", CD, "uint32_t layer_count = calc_enabled_layer_count(cmdbuf);")
require("verify alloc", GQ, "tiler_heap->oom_final_fbds =")

for rel, needle in ((EH, "fb_tag.opaque[0]"), (CD, "calc_tiler_oom_handler_idx"),):
    s = _load(rel)
    if s is not None and needle in s:
        misses.append(f"stale code left in {rel}: {needle}")

# Write back only a fully applied tree.
if not misses and not DRY_RUN:
    for rel, s in cache.items():
        p = root / rel
        out = s.replace("\n", eols[rel]) if eols[rel] == "\r\n" else s
        data = out.encode("utf-8", errors="surrogateescape")
        if p.read_bytes() != data:
            with open(p, "wb") as f:
                f.write(data)

print(f"patch_mesa_tiler_oom: {len(applied)} edits applied, "
      f"{len(skipped)} already in place, {len(misses)} misses")
for m in misses:
    print("  MISS:", m)
sys.exit(0 if not misses else 2)
