# AI Auto Sync

AI Auto Sync is optional and runs locally. PyLrcGet works fully without it.

Open **Settings > AI Sync > Manage AI runtime** to install missing AI packages.
You can also select a track and click **Sync with AI** to open setup when needed.

For a batch, select multiple tracks (or Ctrl+A for the current track list), then
choose **Sync with AI** in the selection bar or **Sync selected tracks with AI**
from the context menu. Tracks run one at a time; instrumental tracks, missing
audio and tracks without lyrics are skipped. Results stay as unsaved drafts.
Cancel stops the current sync and queue; drafts already completed remain available.

AI setup installs a tested combination of Torch 2.8.0, Torchaudio 2.8.0 and
WhisperX 3.8.6. It also prepares the English pronunciation dictionaries in the
application's `nltk_data` cache. Missing data or unsupported core package versions
are reported for repair through **Manage AI runtime**.

CPU forces processor execution; Auto selects an available accelerator, while
the English alignment model itself stays on the CPU where it runs faster.
Explicit CUDA reports an error when CUDA is unavailable. Manual timing hints use
guided alignment. The fuzzy threshold applies to fallback text matching. With
Demucs enabled, English lyrics are aligned against the song and its separated
vocals together; separation always runs with an accelerator and, on CPU, only
when the first alignment looks inconsistent.

See the [local AI validation report](AI_VALIDATION.md) for tested configurations
and measured timing limits.

```powershell
python -m pip install -e ".[ai]"
```

The packaged app can install the AI stack into its own runtime without a
system Python or Git installation. On the first install, it downloads and verifies a
pinned Python 3.13.15 bootstrap, caches it locally, and installs the AI stack
into an isolated runtime. WhisperX supports the multilingual path;
`lyrics-aligner` is used for English when it is available. CUDA is selected
automatically when available, but GPU is not guaranteed to be faster for every
backend. AI packages and models are still downloaded separately and can be
large. The bootstrap distribution is provided by
[python-build-standalone](https://github.com/astral-sh/python-build-standalone);
its license files are retained with the cached runtime.

To use a separately installed Python 3.13.15 bootstrap explicitly:

```powershell
$env:PYLRCGET_AI_BOOTSTRAP_PYTHON = "C:\Path\to\python.exe"
```

Optional Demucs adds separated-vocal evidence to English alignment and is not
required for the base AI workflow.
