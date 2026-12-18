from vllm_omni.entrypoints.cli.main import main
from vllm_omni.entrypoints.openai.tts_adapters import TTS_ADAPTER_REGISTRY
from vllm_omni.entrypoints.openai.tts_adapters.breeze_tts_2 import BreezeTTS2Adapter


class LocalBreezeAdapter(BreezeTTS2Adapter):
    def validate(self, request):
        if request.voice not in (None, 'default'):
            if request.ref_audio is not None or request.ref_text is not None:
                return 'Choose either an uploaded Breeze voice or an inline reference'
            error = self.ctx.server._apply_uploaded_speaker(request)
            if error:
                return error
            if request.ref_audio is None:
                return 'Unknown Breeze voice'
            request.voice = 'default'
        return super().validate(request)


if __name__ == '__main__':
    TTS_ADAPTER_REGISTRY[LocalBreezeAdapter.name] = LocalBreezeAdapter
    main()
