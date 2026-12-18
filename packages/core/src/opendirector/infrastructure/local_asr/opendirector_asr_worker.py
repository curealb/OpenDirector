from __future__ import annotations

from typing import TYPE_CHECKING

import torch
from vllm.v1.worker.gpu.async_utils import AsyncOutput
from vllm_metal.pytorch_backend.worker import MPSWorker

if TYPE_CHECKING:
    from vllm.v1.core.sched.output import GrammarOutput
    from vllm.v1.outputs import AsyncModelRunnerOutput, ModelRunnerOutput


class TranscriptionWorker(MPSWorker):
    def sample_tokens(self, grammar_output: GrammarOutput | None) -> ModelRunnerOutput | AsyncModelRunnerOutput | None:
        torch.mps.synchronize()
        output = super().sample_tokens(grammar_output)
        if isinstance(output, AsyncOutput):
            output.recorded_copy_event = output.copy_event
            output.copy_event = torch.mps
        return output
