# Heroic #3 Blueprint: `winevulkan` Win64 Batched Command-Ring (Including `vkUpdateDescriptorSetWithTemplate`)

**Status:** `BLOCKED_ON_MINGW_SYSROOT` (`x86_64-w64-mingw32-gcc` is not installed on this host, so building a PE64 `winevulkan.dll` requires `sudo pacman -S mingw-w64-gcc` + GE-Proton11-11 Wine source).

## Empirical Justification (Verified Against `perf_samples.txt` & `objdump`)
- On `VKRenderThread` (`tid=104038` primary `7.95%`, `tid=104061` `3.40%`, `tid=104060` `3.38%`), `__wine_unix_call_dispatcher` (`ntdll.so`) + `winevulkan.{dll,so}` consumes **`14.74%` of primary `tid=104038`** and **`~9.3%` of helper threads** (`1.97%` global CPU).
- Round 4 (`patch_ntdll_mxcsr.py`) proved the per-call Zen 3 Win64↔Unix ABI boundary cannot be shortened; amortization (batching N calls per Unix crossing) is the only path forward.
- Resolving all `winevulkan.dll` samples proves:
  - Void `vkCmd*` calls = **`80.4%`** (`82/102`),
  - Void **`vkUpdateDescriptorSetWithTemplate`** = **`14.7%`** (`15/102`, `#1` single function in `winevulkan.dll`!),
  - Combined batchable share = **`95.1%`**.
- `36.6%` (`30/82`) of `vkCmd*` calls pass caller-stack pointers (`vkCmdBindDescriptorSets`, `vkCmdBindVertexBuffers`, `vkCmdSetViewportWithCountEXT`, `vkCmdSetScissorWithCountEXT`, `vkCmdBeginRenderingKHR`, `vkCmdPushConstants`). Deep-copying small variable payloads into the per-`VkCommandBuffer` ring is mandatory (flushing on pointer commands would defeat batching).

## Exact Patch Architecture (`dlls/winevulkan/make_vulkan`)
1. Attach a 64 KiB bump-allocated ring buffer (`struct wine_cmd_ring`) to each client-side `VkCommandBuffer` wrapper in `winevulkan.dll`.
2. In `make_vulkan`, emit inline PE64 ring-append stubs for:
   - Top void `vkCmd*` calls (deep-copying `pDynamicOffsets`, `pViewports`, `pScissors`, `pBuffers`/`pOffsets`, `pValues` push constants, `VkRenderingInfoKHR`),
   - Void `vkUpdateDescriptorSetWithTemplate` (deep-copying `template->data_size` bytes captured during `vkCreateDescriptorUpdateTemplate`, flushed prior to `vkCmdBindDescriptorSets` / `vkQueueSubmit`).
3. Mandatory flush hooks: `vkEndCommandBuffer`, `vkCmdExecuteCommands` (flush secondary buffers first), `vkResetCommandBuffer`, `vkResetCommandPool`, `vkFreeCommandBuffers`, `vkDestroyCommandPool`, `vkQueueSubmit` / `vkQueueSubmit2`.
4. Compile `winevulkan.so` with `-DWINE_NO_TRACE_MSGS` to strip `__wine_dbch_vulkan` runtime branch checks from `thunk64_vkAllocateDescriptorSets` (`35.1%` of `winevulkan.so`) and `thunk64_vkResetCommandBuffer` (`12.6%`).

## Next Step When Ready to Build
Install `mingw-w64-gcc`, clone Valve/GE-Proton11-11 Wine source matching `GE-Proton11-11-deadlock`, apply the `make_vulkan` generator patch, back up `winevulkan.dll` & `winevulkan.so` to `.hoppcx-orig`, and run an interleaved 3-round `+timedemoquit` A/B test with `perf` confirming `ntdll.so` crossings drop `>70%`.
