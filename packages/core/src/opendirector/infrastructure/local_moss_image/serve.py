from pathlib import Path
import sys

from vllm_omni.diffusion.registry import register_diffusion_model
from vllm_omni.entrypoints.cli.main import main


sys.path.insert(0, str(Path(__file__).resolve().parent))
register_diffusion_model('MOSSImagePipeline', 'opendirector_moss_image', 'DistilledPipeline')

if __name__ == '__main__':
    from opendirector_moss_image import DistilledPipeline

    DistilledPipeline.adapter_path = Path(sys.argv.pop(1))
    DistilledPipeline.adapter_sha256 = sys.argv.pop(1)
    main()
