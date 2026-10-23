Vendored subset of SpeexDSP 1.2.1 (BSD, see COPYING): the MDF acoustic echo canceller (mdf.c) and the preprocessor
(preprocess.c, used only for residual-echo suppression), with smallft as the FFT. Source:
https://downloads.xiph.org/releases/speex/speexdsp-1.2.1.tar.gz (sha256 8c777343e4a6399569c72abc38a95b24db56882c83dbdb6c6424a5f4aeb54d3d).
Files are unmodified; config.h and speex/speexdsp_config_types.h are hand-written. Used by native/mic_aec.c.
