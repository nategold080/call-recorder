// aec_sim: run the recorder's mic echo canceller (native/mic_aec.c) offline.
//
//   aec_sim MIC.wav SYS.wav OUT.wav [tail_ms lead_ms suppress]   re-run AEC on a recorded raw mic + system-audio pair
//   aec_sim --selftest                                             synthetic echo + near-end speech: checks attenuation
//                                                                  and that the near end survives (exit 1 on failure)
// WAVs: 16 kHz mono int16 (the recorder's tracks; convert m4a with ffmpeg -ac 1 -ar 16000). Built by native/tests/run.sh.
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "../mic_aec.h"

static int16_t *read_wav(const char *p, size_t *n) {
  FILE *f = fopen(p, "rb");
  if (!f) return NULL;
  char id[4]; uint32_t sz; unsigned char hdr[12];
  if (fread(hdr, 12, 1, f) != 1 || memcmp(hdr, "RIFF", 4) || memcmp(hdr + 8, "WAVE", 4)) { fclose(f); return NULL; }
  while (fread(id, 4, 1, f) == 1 && fread(&sz, 4, 1, f) == 1) {
    if (!memcmp(id, "data", 4)) {
      if (sz == 0 || sz == 0xFFFFFFFF) { long here = ftell(f); fseek(f, 0, SEEK_END); sz = (uint32_t)(ftell(f) - here); fseek(f, here, SEEK_SET); }
      int16_t *s = malloc(sz);
      *n = fread(s, 2, sz / 2, f);
      fclose(f);
      return s;
    }
    fseek(f, sz + (sz & 1), SEEK_CUR);
  }
  fclose(f);
  return NULL;
}

static void write_wav(const char *p, const int16_t *s, size_t n) {
  FILE *f = fopen(p, "wb");
  uint32_t v; uint16_t h;
  fwrite("RIFF", 4, 1, f); v = 36 + (uint32_t)n * 2; fwrite(&v, 4, 1, f); fwrite("WAVEfmt ", 8, 1, f);
  v = 16; fwrite(&v, 4, 1, f); h = 1; fwrite(&h, 2, 1, f); fwrite(&h, 2, 1, f);
  v = 16000; fwrite(&v, 4, 1, f); v = 32000; fwrite(&v, 4, 1, f); h = 2; fwrite(&h, 2, 1, f); h = 16; fwrite(&h, 2, 1, f);
  fwrite("data", 4, 1, f); v = (uint32_t)n * 2; fwrite(&v, 4, 1, f); fwrite(s, 2, n, f);
  fclose(f);
}

// Feeds like the recorder: reference in 10 ms bursts, mic in 4096-sample (at 48 kHz, ~1365 at 16 kHz) chunks, a pump
// every 100 ms; the reference runs `skew` samples ahead of the mic's arrival.
static size_t process(mic_aec *a, const int16_t *mic, size_t nm, const int16_t *sys, size_t ns, int16_t *out) {
  size_t got = 0, ri = 0, mi = 0;
  const size_t chunk = 1365, rb = 160;
  for (size_t t = 0; mi < nm; t += rb) {
    size_t rend = t + rb < ns ? t + rb : ns;
    if (ri < rend) { mic_aec_ref(a, (int64_t)ri, sys + ri, rend - ri); ri = rend; }
    if (t >= mi + chunk && mi < nm) {
      size_t k = nm - mi < chunk ? nm - mi : chunk;
      got += mic_aec_mic(a, mic + mi, k, (int64_t)mi, out + got, nm - got);
      mi += k;
    }
    if (t % 1600 == 0) got += mic_aec_mic(a, NULL, 0, -1, out + got, nm - got);
  }
  got += mic_aec_drain(a, out + got, nm - got);
  return got;
}

static double rms(const int16_t *s, size_t a, size_t b) {
  double e = 0;
  for (size_t i = a; i < b; i++) e += (double)s[i] * s[i];
  return b > a ? sqrt(e / (b - a)) / 32768 : 0;
}

static int selftest(void) {
  const size_t N = 16000 * 12;
  int16_t *far = calloc(N, 2), *mic = calloc(N, 2), *near = calloc(N, 2), *out = calloc(N, 2);
  srand(7);
  // Far end: speech-like noise bursts (seconds 1-5 and 7-11). Near end: a 220 Hz vowel-ish tone, seconds 5.5-6.5 and
  // 9-10 (double talk). Echo: the far end delayed 4 ms and 30 ms (two paths), scaled down, plus a little room noise.
  for (size_t i = 0; i < N; i++) {
    double t = i / 16000.0;
    int on = (t > 1 && t < 5) || (t > 7 && t < 11);
    double env = on ? 0.5 + 0.5 * sin(2 * M_PI * 3 * t) : 0;
    far[i] = (int16_t)(env * ((rand() % 20001) - 10000) * 0.8);
    int nn = (t > 5.5 && t < 6.5) || (t > 9 && t < 10);
    near[i] = nn ? (int16_t)(4000 * (sin(2 * M_PI * 220 * t) + 0.5 * sin(2 * M_PI * 440 * t))) : 0;
  }
  for (size_t i = 0; i < N; i++) {
    double e = 0;
    if (i >= 64) e += 0.35 * far[i - 64];
    if (i >= 480) e += 0.15 * far[i - 480];
    mic[i] = (int16_t)fmax(-32768, fmin(32767, e + near[i] + ((rand() % 61) - 30)));
  }
  mic_aec *a = mic_aec_new(16000, 160, 4096, 320, 4000, 1);
  size_t n = process(a, mic, N, far, N, out);
  // The echo-only stretch after the delay is measured and the filter has re-converged (seconds 7.5-9) and the
  // near-end-only stretch (5.6-6.4).
  double in_e = rms(mic, 120000, 144000), out_e = rms(out, 120000, 144000);
  double erle = 20 * log10(in_e / fmax(out_e, 1e-9));
  double near_in = rms(near, 89600, 102400), near_out = rms(out, 89600, 102400);
  double keep = near_out / near_in;
  mic_aec_stats st = mic_aec_get_stats(a);
  printf("selftest: %zu/%zu samples out, echo attenuation %.1f dB, near-end kept %.2f, frames %lld (ref missing %lld), "
         "delay %lld (true 64)\n", n, N, erle, keep, st.frames, st.ref_missing, st.delay);
  mic_aec_free(a);
  int ok = n == N && erle >= 15 && keep > 0.7 && keep < 1.3 && st.delay >= 60 && st.delay <= 68;
  printf("%s\n", ok ? "PASS aec selftest" : "FAIL aec selftest");
  return ok ? 0 : 1;
}

int main(int argc, char **argv) {
  if (argc >= 2 && !strcmp(argv[1], "--selftest")) return selftest();
  if (argc < 4) { fprintf(stderr, "usage: aec_sim MIC.wav SYS.wav OUT.wav [tail_ms lead_ms suppress] | --selftest\n"); return 2; }
  size_t nm = 0, ns = 0;
  int16_t *mic = read_wav(argv[1], &nm), *sys = read_wav(argv[2], &ns);
  if (!mic || !sys) { fprintf(stderr, "aec_sim: can't read the wavs\n"); return 2; }
  int tail = argc > 4 ? atoi(argv[4]) * 16 : 4096, lead = argc > 5 ? atoi(argv[5]) * 16 : 320, sup = argc > 6 ? atoi(argv[6]) : 1;
  mic_aec *a = mic_aec_new(16000, 160, tail, lead, 4000, sup);
  int16_t *out = calloc(nm, 2);
  size_t n = process(a, mic, nm, sys, ns, out);
  write_wav(argv[3], out, n);
  mic_aec_stats st = mic_aec_get_stats(a);
  printf("frames %lld, ref active %lld, ref missing %lld, attenuation while the far end plays %.1f dB, delay %.1f ms "
         "(conf %.0f, realigned %lld)\n", st.frames, st.ref_active, st.ref_missing,
         10 * log10(st.in_energy / fmax(st.out_energy, 1e-12)), st.delay / 16.0, st.delay_conf, st.realigned);
  mic_aec_free(a);
  return 0;
}
