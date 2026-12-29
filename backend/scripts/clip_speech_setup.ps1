# Optional local workers, separate from the production and v1 OCR environments.
$ErrorActionPreference = 'Stop'
$root = if ($env:CLIP_RECOGNITION_MODELS) { $env:CLIP_RECOGNITION_MODELS } else { 'D:\HongMaiCache\recognition' }
$backend = Split-Path $PSScriptRoot -Parent
$python = Join-Path $backend '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python)) { throw 'Initialize the local backend first.' }
foreach ($name in @('speech-env','ocr-env')) {
    $venv = Join-Path $root $name
    if (-not (Test-Path -LiteralPath (Join-Path $venv 'Scripts\python.exe'))) {
        & uv.exe venv $venv --python $python
        if ($LASTEXITCODE) { throw "Cannot initialize $name" }
    }
}
$worker = Join-Path $root 'speech-env\Scripts\python.exe'
$ocr = Join-Path $root 'ocr-env\Scripts\python.exe'
& uv.exe pip install --python $worker 'https://download.pytorch.org/whl/cu121/torch-2.5.1%2Bcu121-cp312-cp312-win_amd64.whl' 'https://download.pytorch.org/whl/cu121/torchaudio-2.5.1%2Bcu121-cp312-cp312-win_amd64.whl' 'transformers==4.57.6' 'accelerate==1.12.0' 'numpy==1.26.4' 'scipy==1.15.3' 'scikit-learn==1.7.2' 'nagisa==0.2.11' librosa soundfile soynlp sox pytz av pillow
if ($LASTEXITCODE) { throw 'Speech dependencies failed' }
& uv.exe pip install --python $worker --no-deps 'qwen-asr==0.0.6' 'qwen-omni-utils==0.0.9' 'qwen-vl-utils==0.0.14'
if ($LASTEXITCODE) { throw 'Speech worker install failed' }
& uv.exe pip install --python $ocr 'rapidocr==3.10.1' 'onnxruntime==1.20.1' 'numpy==2.2.6' 'opencv-python-headless<5' opencc-python-reimplemented
if ($LASTEXITCODE) { throw 'Text worker install failed' }
& $worker -I -c 'import torch, qwen_asr; assert torch.cuda.is_available()'
if ($LASTEXITCODE) { throw 'Local GPU runtime unavailable' }
& $python (Join-Path $PSScriptRoot 'clip_speech_models.py')
if ($LASTEXITCODE) { throw 'Model verification failed' }
& $ocr -c 'import sys, numpy as np, cv2; sys.path.insert(0,sys.argv[1]); from clip_caption_scan import engine; image=np.zeros((120,420,3),np.uint8); cv2.putText(image,"Review 123",(16,76),cv2.FONT_HERSHEY_SIMPLEX,2,(255,255,255),3); assert engine()(image).txts' $PSScriptRoot
if ($LASTEXITCODE) { throw 'PP-OCRv5 Mobile not ready' }
