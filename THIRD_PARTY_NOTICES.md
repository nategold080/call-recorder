# Third-Party Notices

Call Recorder includes a vendored subset of SpeexDSP in its native macOS app.
The app build copies that component's `COPYING` file to
`Contents/Resources/COPYING`. The installer also installs the `whisper-cpp`
and `ffmpeg` command-line tools with Homebrew, and downloads model files from
Hugging Face into the user's local model cache. Those tools and model files are
not included in the app bundle.

## SpeexDSP

Call Recorder vendors an unmodified subset of SpeexDSP 1.2.1: the MDF echo
canceller and preprocessor sources used by `native/mic_aec.c`. The vendored
source and origin are described in [`native/speexdsp/README.md`](native/speexdsp/README.md).
It is distributed under the BSD-style license below, copied from
[`native/speexdsp/COPYING`](native/speexdsp/COPYING). The build places the same
license text at `Nate's Call Recorder.app/Contents/Resources/COPYING`.

```text
Copyright 2002-2008  Xiph.org Foundation
Copyright 2002-2008  Jean-Marc Valin
Copyright 2005-2007  Analog Devices Inc.
Copyright 2005-2008  Commonwealth Scientific and Industrial Research
                      Organisation (CSIRO)
Copyright 1993, 2002, 2006 David Rowe
Copyright 2003       EpicGames
Copyright 1992-1994  Jutta Degener, Carsten Bormann

Redistribution and use in source and binary forms, with or without
modification, are permitted provided that the following conditions
are met:

- Redistributions of source code must retain the above copyright
  notice, this list of conditions and the following disclaimer.

- Redistributions in binary form must reproduce the above copyright
  notice, this list of conditions and the following disclaimer in the
  documentation and/or other materials provided with the distribution.

- Neither the name of the Xiph.org Foundation nor the names of its
  contributors may be used to endorse or promote products derived from
  this software without specific prior written permission.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS
``AS IS'' AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT
LIMITED TO, THE IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A
PARTICULAR PURPOSE ARE DISCLAIMED.  IN NO EVENT SHALL THE FOUNDATION OR
CONTRIBUTORS BE LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL,
EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT LIMITED TO,
PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES; LOSS OF USE, DATA, OR
PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON ANY THEORY OF
LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT (INCLUDING
NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE OF THIS
SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.
```

## whisper.cpp

The installer runs `brew install whisper-cpp`; the executable is installed
separately by Homebrew and is not copied into the app bundle. The whisper.cpp
project is licensed under the MIT License. See the upstream
[`LICENSE`](https://github.com/ggml-org/whisper.cpp/blob/master/LICENSE).

## FFmpeg

The installer runs `brew install ffmpeg`; FFmpeg is installed separately by
Homebrew and is not copied into the app bundle. FFmpeg upstream describes its
base license as LGPL 2.1-or-later, with optional GPL 2-or-later components that
make the resulting FFmpeg build GPL. The current Homebrew `ffmpeg` formula is
marked GPL-3.0-or-later, so the license of a particular Homebrew build should
be checked against the formula and build that supplied it.

- [FFmpeg license and legal considerations](https://www.ffmpeg.org/legal.html)
- [Homebrew `ffmpeg` formula](https://formulae.brew.sh/formula/ffmpeg)

## Whisper model weights

The installer downloads Whisper model weights from
[`ggerganov/whisper.cpp`](https://huggingface.co/ggerganov/whisper.cpp),
including the configured `ggml-<model>.bin` and, unless the selected model is
`small.en`, `ggml-small.en.bin` for Live Assist. The repository describes them
as converted OpenAI Whisper models and declares MIT. OpenAI's upstream project
also states that Whisper's code and model weights are released under the MIT
License.

- [Hugging Face model repository and license metadata](https://huggingface.co/ggerganov/whisper.cpp)
- [OpenAI Whisper license](https://github.com/openai/whisper/blob/main/LICENSE)
- [OpenAI Whisper README, model-weight license statement](https://github.com/openai/whisper#license)

## Silero VAD model

The installer downloads `ggml-silero-v5.1.2.bin` from
[`ggml-org/whisper-vad`](https://huggingface.co/ggml-org/whisper-vad). That
repository's model card metadata declares MIT. The upstream Silero VAD project
also publishes an MIT license and describes Silero VAD as MIT licensed. Its
maintainer has answered that Silero VAD model weights are MIT licensed in a
discussion about a later v6.2.3 ONNX model; that discussion does not name this
v5.1.2 ggml file, so the exact download repository metadata and upstream
license are the sources for this file.

- [Hugging Face repository and MIT metadata](https://huggingface.co/ggml-org/whisper-vad/blob/main/README.md)
- [Silero VAD upstream license](https://github.com/snakers4/silero-vad/blob/master/LICENSE)
- [Silero maintainer's license clarification](https://github.com/snakers4/silero-vad/discussions/817)
