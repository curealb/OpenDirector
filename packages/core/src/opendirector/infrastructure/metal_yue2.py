# SPDX-License-Identifier: Apache-2.0
# Adapted from vllm-metal, vllm_metal/pytorch_backend/models/yue2.py.
"""YuE2 device placement and synchronous acoustic completion on MPS."""

import torch


def install(model_config):
    if "Yue2ForCausalLM" not in model_config.architectures:
        return

    from vllm_omni.model_executor.models.yue2.runtime import (
        BatchedSynthesisQueue,
        Yue2Backbone,
        Yue2ForCausalLM,
    )

    class MPSYue2ForCausalLM(Yue2ForCausalLM):
        def __init__(self, *, vllm_config, prefix=""):
            super().__init__(vllm_config=vllm_config, prefix=prefix)
            if isinstance(self._synthesis, BatchedSynthesisQueue):
                raise NotImplementedError(
                    "YuE2 on MPS requires the default unbatched NAR and VAE settings"
                )

        def _capture_constants(self, extra_args, input_ids):
            super()._capture_constants(extra_args, input_ids)
            for rid, _, _ in self._step_rows:
                state = self._states.get(rid)
                if state is not None and state.generator.device.type == "cpu":
                    state.generator = torch.Generator(device="mps").manual_seed(
                        state.constants.seed
                    )

        def _vae_model(self, device):
            return super()._vae_model(torch.device("mps"))

        def _queue_synthesis(self, state):
            if not state.history:
                self._ship_audio(
                    state.request_id, torch.zeros((2, 0)), state.truncated, error=True
                )
                return
            Yue2Backbone._finish_request_safely(
                self, state, hit_end=not state.truncated
            )

        def poll_audio(self):
            ready = {
                rid: BatchedSynthesisQueue._payload(audio, error, truncated)
                for rid, audio, truncated, error in self._audio_queue
            }
            self._audio_queue.clear()
            return ready

    model_config.registry.register_model("Yue2ForCausalLM", MPSYue2ForCausalLM)
