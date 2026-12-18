from pathlib import Path
import sys

from vllm_omni.entrypoints.cli.main import main


if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    sys.argv.extend(['--worker-cls', 'opendirector_asr_worker.TranscriptionWorker'])
    main()
