# Blueprint: `winevulkan` Win64 batched command ring

**Status:** Not yet built (`x86_64-w64-mingw32-gcc` is not installed on the test machine; building a PE64 `winevulkan.dll` needs `mingw-w64-gcc` and the matching Wine source tree).

## What `perf` showed

On `VKRenderThread` (primary `7.95%` global CPU, two helpers at `3.40%` and `3.38%`), `__wine_unix_call_dispatcher` (`ntdll.so`) plus `winevulkan.{dll,so}` takes `14.74%` of the primary render thread and around `9.3%` of each helper (`1.97%` global CPU).

Earlier testing showed we cannot shave the per-call Zen 3 Win64-to-Unix transition itself, so batching multiple Vulkan calls into a single Unix crossing is the remaining lever. Breaking down all `winevulkan.dll` samples:
- Void `vkCmd*` calls: `80.4%` (`82/102`)
- Void `vkUpdateDescriptorSetWithTemplate`: `14.7%` (`15/102`, the single hottest function in `winevulkan.dll`)
- Combined batchable share: `95.1%`

`36.6%` (`30/82`) of `vkCmd*` calls pass caller-stack pointers (`vkCmdBindDescriptorSets`, `vkCmdBindVertexBuffers`, `vkCmdSetViewportWithCountEXT`, `vkCmdSetScissorWithCountEXT`, `vkCmdBeginRenderingKHR`, `vkCmdPushConstants`). Those small payloads have to be deep-copied into the ring buffer, otherwise flushing on pointer commands wipes out the batching gain.

## Patch layout (`dlls/winevulkan/make_vulkan`)

1. Attach a 64 KiB bump-allocated ring buffer (`struct wine_cmd_ring`) to each client-side `VkCommandBuffer` wrapper in `winevulkan.dll`.
2. Emit inline PE64 ring-append stubs in `make_vulkan` for:
   - The hot void `vkCmd*` calls (deep-copying `pDynamicOffsets`, `pViewports`, `pScissors`, `pBuffers`/`pOffsets`, `pValues`, and `VkRenderingInfoKHR`).
   - Void `vkUpdateDescriptorSetWithTemplate` (deep-copying `template->data_size` bytes captured in `vkCreateDescriptorUpdateTemplate`, flushed before `vkCmdBindDescriptorSets` or `vkQueueSubmit`).
3. Flush on `vkEndCommandBuffer`, `vkCmdExecuteCommands` (flush secondary buffers first), `vkResetCommandBuffer`, `vkResetCommandPool`, `vkFreeCommandBuffers`, `vkDestroyCommandPool`, and `vkQueueSubmit` / `vkQueueSubmit2`.
4. Compile `winevulkan.so` with `-DWINE_NO_TRACE_MSGS` to drop `__wine_dbch_vulkan` checks in `thunk64_vkAllocateDescriptorSets` (`35.1%` of `winevulkan.so`) and `thunk64_vkResetCommandBuffer` (`12.6%`).

## When ready to build

Install `mingw-w64-gcc`, pull the Wine tree matching your Proton build, patch `make_vulkan`, back up `winevulkan.dll` and `winevulkan.so`, and run a 3-round interleaved `+timedemoquit` A/B with `perf` to check that `ntdll.so` crossings drop by more than 70%.
