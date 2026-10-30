// lofi 背景音樂：WebAudio 即時合成（不用音檔），三首曲子的和弦、旋律、節奏照搬原版。
// 與原版的差異：拿掉背景白噪音層（黑膠爆音、雨聲、風聲），只留音樂本身。
import { clamp, mulberry32 } from '../art/paint';

interface Track { name: string; bpm: number; swing: number; cut: number; bell: boolean; snare: boolean; chords: number[][]; bass: number[]; scale: number[] }
export const TRACKS: Track[] = [
  { name: '午後咖啡', bpm: 72, swing: 0.2, cut: 2300, bell: false, snare: true,
    chords: [[55, 58, 62, 65, 69], [48, 52, 55, 58, 62], [53, 57, 60, 64, 67], [50, 53, 57, 60, 64]], bass: [43, 36, 41, 38], scale: [65, 67, 69, 72, 74, 77] },
  { name: '竹林小雨', bpm: 64, swing: 0.12, cut: 1800, bell: false, snare: false,
    chords: [[57, 60, 64, 67, 71], [53, 57, 60, 64, 67], [48, 52, 55, 59, 62], [52, 55, 59, 62, 66]], bass: [45, 41, 36, 40], scale: [69, 72, 74, 76, 79, 81] },
  { name: '星空夜盤', bpm: 78, swing: 0.16, cut: 2800, bell: true, snare: true,
    chords: [[51, 55, 58, 62, 65], [48, 51, 55, 58, 62], [56, 60, 63, 67, 70], [58, 62, 65, 68, 72]], bass: [39, 36, 44, 46], scale: [70, 72, 75, 77, 79, 82] },
];

const KEY_TRACK = 'pandaPark2.music', KEY_VOL = 'pandaPark2.vol';
const mtof = (m: number) => 440 * Math.pow(2, (m - 69) / 12);

export class Music {
  private ac: AudioContext | null = null;
  private out!: GainNode; private bus!: GainNode; private noise!: AudioBuffer;
  private timer = 0; private cur = -1; private nextT = 0; private stepI = 0; private bar = 0; private mel = 72;
  private rr = mulberry32(7);
  want = 0; vol = 0.85;
  onChange: () => void = () => {};

  constructor() {
    try {
      const t = localStorage.getItem(KEY_TRACK); if (t !== null) this.want = +t;
      const v = localStorage.getItem(KEY_VOL); if (v !== null) this.vol = clamp(+v, 0, 1);
    } catch { /* 讀不到設定就用預設值 */ }
  }

  get playing() { return this.cur >= 0 && !!this.ac && this.ac.state === 'running'; }
  get blocked() { return this.want >= 0 && (!this.ac || this.ac.state !== 'running'); }

  private init(): boolean {
    if (this.ac) return true;
    const AC = window.AudioContext || (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
    if (!AC) return false;
    const ac = new AC(); this.ac = ac;
    this.out = ac.createGain(); this.out.gain.value = 0;
    const comp = ac.createDynamicsCompressor(); comp.threshold.value = -14; comp.ratio.value = 4; comp.knee.value = 8;
    const lp = ac.createBiquadFilter(); lp.type = 'lowpass'; lp.frequency.value = 4200; lp.Q.value = 0.3;
    // 錄音帶抖動：用 LFO 微調延遲時間
    const wow = ac.createDelay(0.05); wow.delayTime.value = 0.012;
    const lfo = ac.createOscillator(); lfo.frequency.value = 0.45; const lg = ac.createGain(); lg.gain.value = 0.0018;
    lfo.connect(lg).connect(wow.delayTime); lfo.start();
    this.bus = ac.createGain();
    this.bus.connect(wow).connect(lp).connect(comp).connect(this.out).connect(ac.destination);
    // 鼓組用的短雜訊（只用在小鼓與腳踏鈸的一瞬間，不是持續的背景噪音）
    const len = ac.sampleRate; this.noise = ac.createBuffer(1, len, ac.sampleRate);
    const d = this.noise.getChannelData(0); for (let i = 0; i < len; i++) d[i] = Math.random() * 2 - 1;
    return true;
  }

  private env(g: GainNode, t: number, a: number, peak: number, dec: number, sus: number, rel: number, end: number) {
    g.gain.setValueAtTime(0.0001, t); g.gain.exponentialRampToValueAtTime(peak, t + a);
    g.gain.exponentialRampToValueAtTime(Math.max(0.0002, peak * sus), t + a + dec);
    g.gain.setValueAtTime(Math.max(0.0002, peak * sus), end); g.gain.exponentialRampToValueAtTime(0.0001, end + rel);
  }
  private osc(type: OscillatorType, f: number, t: number, stop: number, dst: AudioNode) {
    const o = this.ac!.createOscillator(); o.type = type; o.frequency.value = f; o.connect(dst); o.start(t); o.stop(stop); return o;
  }
  private keys(t: number, m: number, dur: number, vel: number, cut: number) {   // 電鋼琴
    const ac = this.ac!, f = mtof(m), g = ac.createGain(), flt = ac.createBiquadFilter();
    flt.type = 'lowpass'; flt.frequency.value = cut; g.connect(flt).connect(this.bus);
    this.env(g, t, 0.012, vel, 0.4, 0.35, 0.5, t + dur); const s = t + dur + 0.6;
    this.osc('sine', f, t, s, g); const g2 = ac.createGain(); g2.gain.value = 0.16; g2.connect(g); this.osc('triangle', f * 2.002, t, s, g2);
    const g3 = ac.createGain(); g3.connect(this.bus); g3.gain.setValueAtTime(vel * 0.06, t); g3.gain.exponentialRampToValueAtTime(0.0001, t + 0.09); this.osc('sine', f * 7, t, t + 0.1, g3);
  }
  private bass(t: number, m: number, dur: number, vel: number) {
    const ac = this.ac!, g = ac.createGain(), flt = ac.createBiquadFilter(); flt.type = 'lowpass'; flt.frequency.value = 420; g.connect(flt).connect(this.bus);
    this.env(g, t, 0.02, vel, 0.25, 0.6, 0.15, t + dur); this.osc('sine', mtof(m), t, t + dur + 0.2, g);
    const g2 = ac.createGain(); g2.gain.value = 0.25; g2.connect(g); this.osc('triangle', mtof(m), t, t + dur + 0.2, g2);
  }
  private kick(t: number, vel: number) {
    const g = this.ac!.createGain(); g.connect(this.bus); g.gain.setValueAtTime(vel, t); g.gain.exponentialRampToValueAtTime(0.001, t + 0.38);
    const o = this.osc('sine', 110, t, t + 0.4, g); o.frequency.setValueAtTime(115, t); o.frequency.exponentialRampToValueAtTime(42, t + 0.14);
  }
  private hit(t: number, dur: number, vel: number, type: BiquadFilterType, f: number, q = 0.7) {   // 小鼓／腳踏鈸
    const ac = this.ac!, s = ac.createBufferSource(); s.buffer = this.noise;
    const flt = ac.createBiquadFilter(); flt.type = type; flt.frequency.value = f; flt.Q.value = q;
    const g = ac.createGain(); s.connect(flt).connect(g).connect(this.bus);
    g.gain.setValueAtTime(vel, t); g.gain.exponentialRampToValueAtTime(0.0005, t + dur); s.start(t, Math.random() * 0.5); s.stop(t + dur + 0.02);
  }
  private bell(t: number, m: number, vel: number) {
    const ac = this.ac!, g = ac.createGain(); g.connect(this.bus); g.gain.setValueAtTime(vel, t); g.gain.exponentialRampToValueAtTime(0.0001, t + 1.4);
    this.osc('sine', mtof(m), t, t + 1.5, g); const g2 = ac.createGain(); g2.gain.value = 0.22; g2.connect(g); this.osc('sine', mtof(m) * 3.01, t, t + 1.5, g2);
  }
  private lead(t: number, m: number, dur: number, vel: number) {
    const ac = this.ac!, g = ac.createGain(), flt = ac.createBiquadFilter(); flt.type = 'lowpass'; flt.frequency.value = 1500; g.connect(flt).connect(this.bus);
    this.env(g, t, 0.04, vel, 0.2, 0.6, 0.35, t + dur); this.osc('triangle', mtof(m), t, t + dur + 0.4, g);
    const q = ac.createGain(); q.gain.value = 0.08; q.connect(g); this.osc('sine', mtof(m) * 2, t, t + dur + 0.4, q);
  }

  private schedule(s: number, t: number) {
    const T = TRACKS[this.cur], sd = 60 / T.bpm / 4, i = s % 16, ch = T.chords[this.bar % 4], R = this.rr;
    if (i === 0) {
      ch.forEach((m, k) => this.keys(t + k * 0.018, m, sd * 14, 0.075 - k * 0.006, T.cut));
      this.bass(t, T.bass[this.bar % 4], sd * 6, 0.3);
      if (this.bar % 2 === 1 && R() < 0.5) this.bass(t + sd * 10, T.bass[this.bar % 4] + 7, sd * 4, 0.22);
    }
    if (i === 10 && R() < 0.55) ch.slice(1, 4).forEach((m, k) => this.keys(t + k * 0.015, m + 12, sd * 4, 0.04, T.cut));
    if (i === 14 && R() < 0.5) this.bass(t, T.bass[(this.bar + 1) % 4] - 1, sd * 2, 0.2);
    if (i === 0 || (i === 10 && R() < 0.75) || (i === 7 && R() < 0.3)) this.kick(t, T.snare ? 0.55 : 0.35);
    if ((i === 4 || i === 12) && T.snare) this.hit(t, 0.16, 0.18, 'bandpass', 1700, 0.8);
    if ((i === 4 || i === 12) && !T.snare) this.hit(t, 0.05, 0.07, 'bandpass', 3200, 1.5);
    if (i % 2 === 0) this.hit(t, 0.035, 0.035 + R() * 0.03, 'highpass', 7500); else if (R() < 0.22) this.hit(t, 0.03, 0.025, 'highpass', 8500);
    if ([0, 3, 6, 8, 11, 14].includes(i) && R() < (this.bar % 4 === 3 ? 0.25 : 0.42)) {
      const sc = T.scale; let idx = sc.indexOf(this.mel); if (idx < 0) idx = 2;
      idx = clamp(idx + Math.round((R() - 0.5) * 3), 0, sc.length - 1); this.mel = sc[idx];
      this.lead(t, this.mel, sd * (2 + ((R() * 3) | 0)), 0.05);
    }
    if (T.bell && i % 4 === 2) this.bell(t, ch[((i / 4) | 0) % ch.length] + 12, 0.035);
    if (i === 15) this.bar++;
  }

  private tick = () => {
    if (this.cur < 0 || !this.ac) return;
    const T = TRACKS[this.cur], sd = 60 / T.bpm / 4, ahead = document.hidden ? 1.5 : 0.25;
    while (this.nextT < this.ac.currentTime + ahead) {
      this.schedule(this.stepI, this.nextT + (this.stepI % 2 ? T.swing * sd : 0));
      this.nextT += sd; this.stepI++;
    }
  };

  play(n: number) {
    this.want = n;
    try { localStorage.setItem(KEY_TRACK, String(n)); } catch { /* 存不了設定不影響播放 */ }
    if (n < 0) {
      if (this.ac) {
        const ac = this.ac; this.out.gain.cancelScheduledValues(ac.currentTime); this.out.gain.setTargetAtTime(0, ac.currentTime, 0.15);
        setTimeout(() => { if (this.want < 0) this.cur = -1; }, 700);
      }
      this.onChange(); return;
    }
    if (!this.init()) return;
    const ac = this.ac!;
    if (ac.state === 'suspended') ac.resume();
    this.cur = n; this.stepI = 0; this.bar = 0; this.mel = TRACKS[n].scale[2]; this.rr = mulberry32(n * 97 + 3); this.nextT = ac.currentTime + 0.08;
    this.out.gain.cancelScheduledValues(ac.currentTime); this.out.gain.setValueAtTime(0.0001, ac.currentTime);
    this.out.gain.linearRampToValueAtTime(this.vol * 1.5, ac.currentTime + 1.2);
    if (!this.timer) this.timer = window.setInterval(this.tick, 25);
    this.onChange();
  }

  setVol(v: number) {
    this.vol = clamp(v, 0, 1);
    try { localStorage.setItem(KEY_VOL, String(this.vol)); } catch { /* 忽略 */ }
    if (this.ac && this.cur >= 0) this.out.gain.setTargetAtTime(this.vol * 1.5, this.ac.currentTime, 0.05);
  }

  /** 瀏覽器規定要有使用者操作才能出聲：第一次點擊時呼叫 */
  unlock() {
    if (this.want >= 0 && this.cur < 0) this.play(this.want);
    else if (this.ac && this.ac.state === 'suspended') this.ac.resume().then(() => this.onChange(), () => {});
  }

  /** 切到背景時暫停音訊（省電），回前景再繼續 */
  suspend() { if (this.ac && this.ac.state === 'running') this.ac.suspend(); }
  resume() { if (this.ac && this.want >= 0 && this.ac.state === 'suspended') this.ac.resume(); }
}
