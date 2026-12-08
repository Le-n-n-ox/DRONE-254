// DRONE 254 local server: serves the sim + proxies ElevenLabs (key stays here, never in the browser).
// Run:  node server.js   then open http://127.0.0.1:2540
// Every generated clip is cached in ./audio-cache so each phrase/sound costs credits only once.
const http = require('http'), fs = require('fs'), path = require('path'), crypto = require('crypto');
const mpesa = require('./mpesa-prompt/mpesa'); // M-Pesa STK push (/api/stk, /api/check, /api/info)

const ROOT = __dirname, PORT = 2540, CACHE = path.join(ROOT, 'audio-cache');
fs.mkdirSync(CACHE, { recursive: true });

// --- read .env.txt / .env ---
const env = {};
for (const f of ['.env.txt', '.env']) {
  try {
    for (const line of fs.readFileSync(path.join(ROOT, f), 'utf8').split(/\r?\n/)) {
      const m = line.match(/^\s*([A-Z0-9_]+)\s*=\s*(.*?)\s*$/);
      if (m && m[2]) env[m[1]] = m[2].replace(/^["']|["']$/g, '');
    }
  } catch {}
}
const KEY = env.ELEVENLABS_API_KEY;
const VOICE = env.ELEVENLABS_VOICE_ID || 'JBFqnCBsd6RMkjVDRZzb'; // default premade voice; set ELEVENLABS_VOICE_ID to change
const TTS_MODEL = env.ELEVENLABS_MODEL_ID || 'eleven_v3';         // v3 supports Swahili + [excited]/[laughs] tags
if (!KEY) console.warn('!! ELEVENLABS_API_KEY missing in .env.txt - voice will fall back to the browser');

// Sound effects are fixed server-side so random requests can't burn credits.
const SFX = {
  hum:     { text: 'Agricultural quadcopter drone, four propellers hovering, steady smooth buzzing hum, close up, continuous', dur: 6, loop: true },
  spray:   { text: 'Pressurized crop sprayer nozzles hissing fine liquid mist, steady continuous spray', dur: 4, loop: true },
  tractor: { text: 'Old diesel farm tractor engine idling and chugging, steady continuous rumble', dur: 6, loop: true },
  ping:    { text: 'Short friendly electronic scanner detection beep, clean UI notification', dur: 0.6 },
  chime:   { text: 'Short pleasant success chime, two bright rising notes', dur: 1.2 },
  mode:    { text: 'Short sci-fi interface switch blip, soft', dur: 0.5 },
};

async function eleven(url, body) {
  const r = await fetch('https://api.elevenlabs.io' + url, {
    method: 'POST',
    headers: { 'xi-api-key': KEY, 'Content-Type': 'application/json', Accept: 'audio/mpeg' },
    body: JSON.stringify(body),
  });
  if (!r.ok) throw new Error(`ElevenLabs ${r.status}: ${(await r.text()).slice(0, 300)}`);
  return Buffer.from(await r.arrayBuffer());
}

const pending = new Map(); // de-dupe concurrent requests for the same clip
function cached(file, make) {
  const p = path.join(CACHE, file);
  if (fs.existsSync(p)) return Promise.resolve(fs.readFileSync(p));
  if (!pending.has(file)) {
    pending.set(file, make().then(buf => { fs.writeFileSync(p, buf); return buf; }).finally(() => pending.delete(file)));
  }
  return pending.get(file);
}

const tts = text => cached(
  'tts_' + crypto.createHash('sha1').update(VOICE + '|' + TTS_MODEL + '|' + text).digest('hex').slice(0, 16) + '.mp3',
  () => eleven(`/v1/text-to-speech/${VOICE}?output_format=mp3_44100_128`, { text, model_id: TTS_MODEL })
);

const sfx = name => cached('sfx_' + name + '.mp3', async () => {
  const s = SFX[name], base = { text: s.text, duration_seconds: s.dur, prompt_influence: 0.5 };
  try { return await eleven('/v1/sound-generation', { ...base, loop: !!s.loop, model_id: 'eleven_text_to_sound_v2' }); }
  catch (e) { console.warn('sfx retry without loop:', e.message); return eleven('/v1/sound-generation', base); }
});

const TYPES = { '.html': 'text/html; charset=utf-8', '.js': 'text/javascript', '.css': 'text/css', '.mp3': 'audio/mpeg', '.png': 'image/png', '.jpg': 'image/jpeg', '.json': 'application/json' };

http.createServer(async (req, res) => {
  const u = new URL(req.url, 'http://x');
  // Only allow same-origin pages and file:// (Origin "null") to use the API.
  const origin = req.headers.origin;
  if (origin === 'null') res.setHeader('Access-Control-Allow-Origin', 'null');
  else if (origin && origin !== `http://127.0.0.1:${PORT}` && origin !== `http://localhost:${PORT}` && u.pathname.startsWith('/api/')) {
    res.writeHead(403).end('forbidden'); return;
  }
  try {
    if (u.pathname === '/api/status') {
      res.writeHead(200, { 'Content-Type': 'application/json' }).end(JSON.stringify({ eleven: !!KEY })); return;
    }
    if (await mpesa.handle(req, res, u)) return;
    if (u.pathname === '/pay') { // standalone M-Pesa page
      res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' }).end(fs.readFileSync(path.join(ROOT, 'mpesa-prompt', 'index.html'))); return;
    }
    if (u.pathname === '/api/tts' || u.pathname === '/api/sfx') {
      if (!KEY) { res.writeHead(503).end('no key'); return; }
      let buf;
      if (u.pathname === '/api/tts') {
        const text = (u.searchParams.get('text') || '').trim();
        if (!text || text.length > 400) { res.writeHead(400).end('bad text'); return; }
        buf = await tts(text);
      } else {
        const name = u.searchParams.get('name');
        if (!SFX[name]) { res.writeHead(404).end('unknown sfx'); return; }
        buf = await sfx(name);
      }
      res.writeHead(200, { 'Content-Type': 'audio/mpeg', 'Cache-Control': 'max-age=86400' }).end(buf); return;
    }
    // static files (never serve .env* or hidden files)
    const rel = decodeURIComponent(u.pathname === '/' ? '/index.html' : u.pathname);
    const file = path.normalize(path.join(ROOT, rel));
    // only top-level files are public (keeps mpesa-prompt/config.json and audio-cache private)
    if (path.dirname(file) !== ROOT || /[\\/]\.|\.env|config/i.test(rel) || !TYPES[path.extname(file).toLowerCase()] || !fs.existsSync(file)) {
      res.writeHead(404).end('not found'); return;
    }
    res.writeHead(200, { 'Content-Type': TYPES[path.extname(file).toLowerCase()] }).end(fs.readFileSync(file));
  } catch (e) {
    console.error(e.message);
    res.writeHead(502).end(e.message);
  }
}).listen(PORT, '127.0.0.1', () => {
  console.log(`DRONE 254 running -> http://127.0.0.1:${PORT}  (voice ${VOICE}, model ${TTS_MODEL})`);
  preload();
});

// Pre-download every fixed voice line + sound effect so the game never waits on ElevenLabs.
// Already-cached clips are skipped, so this only spends credits the first time.
async function preload() {
  if (!KEY) return;
  let lines = [];
  try {
    const html = fs.readFileSync(path.join(ROOT, 'index.html'), 'utf8');
    const block = html.slice(html.indexOf('const SW={'), html.indexOf('};', html.indexOf('const SW={')));
    lines = [...block.matchAll(/'((?:[^'\\]|\\.)*)'/g)].map(m => m[1]).filter(t => !t.includes('{')); // skip lines with {numbers}
  } catch (e) { console.warn('preload: could not read voice lines:', e.message); }
  const jobs = [...Object.keys(SFX).map(n => ['sfx', n]), ...lines.map(t => ['tts', t])];
  let done = 0, failed = 0;
  for (const [kind, x] of jobs) {
    try { await (kind === 'sfx' ? sfx(x) : tts(x)); done++; }
    catch (e) { failed++; console.warn(`preload ${kind} failed: ${e.message.slice(0, 120)}`); }
  }
  console.log(`Voices ready: ${done}/${jobs.length} clips cached` + (failed ? ` (${failed} failed - will retry next start)` : ''));
}
