// M-Pesa STK push (Daraja) - same logic as ESP32_RFID/mpesa.py. Settings in config.json next to this file.
const fs = require('fs'), path = require('path');
const cfg = () => JSON.parse(fs.readFileSync(path.join(__dirname, 'config.json'), 'utf8'));
const host = c => c.environment === 'production' ? 'https://api.safaricom.co.ke' : 'https://sandbox.safaricom.co.ke';

let tok = { v: null, exp: 0 };
async function token(c) {
  if (tok.v && Date.now() < tok.exp) return tok.v;
  const r = await fetch(host(c) + '/oauth/v1/generate?grant_type=client_credentials', {
    headers: { Authorization: 'Basic ' + Buffer.from(c.consumer_key + ':' + c.consumer_secret).toString('base64') },
  });
  const j = await r.json().catch(() => ({}));
  if (!j.access_token) throw new Error(`Daraja login failed (HTTP ${r.status}) - check consumer key/secret`);
  tok = { v: j.access_token, exp: Date.now() + ((+j.expires_in || 3599) - 60) * 1000 };
  return tok.v;
}
function password(c) {
  const d = new Date(), p = n => String(n).padStart(2, '0');
  const ts = `${d.getFullYear()}${p(d.getMonth() + 1)}${p(d.getDate())}${p(d.getHours())}${p(d.getMinutes())}${p(d.getSeconds())}`;
  return { Password: Buffer.from(c.shortcode + c.passkey + ts).toString('base64'), Timestamp: ts };
}
async function post(c, url, body) {
  const r = await fetch(host(c) + url, {
    method: 'POST', body: JSON.stringify(body),
    headers: { Authorization: 'Bearer ' + await token(c), 'Content-Type': 'application/json' },
  });
  const t = await r.text();
  try { return JSON.parse(t); } catch { return { errorMessage: `HTTP ${r.status}: ${t.slice(0, 200)}` }; }
}
function to254(phone) {
  let p = String(phone).replace(/\D/g, '');
  if (p.startsWith('0')) p = '254' + p.slice(1);
  else if (p.length === 9) p = '254' + p;
  return /^254[17]\d{8}$/.test(p) ? p : null;
}
async function stkPush(phone) {
  const c = cfg();
  const r = await post(c, '/mpesa/stkpush/v1/processrequest', {
    BusinessShortCode: c.shortcode, ...password(c),
    TransactionType: c.transaction_type || 'CustomerPayBillOnline', Amount: +c.amount || 1,
    PartyA: phone, PartyB: c.shortcode, PhoneNumber: phone,
    CallBackURL: c.callback_url || 'https://example.com/mpesa/callback',
    AccountReference: String(c.account_reference || 'Payment').slice(0, 12), TransactionDesc: String(c.account_reference || 'Payment').slice(0, 13),
  });
  if (String(r.ResponseCode) === '0') return { ok: true, id: r.CheckoutRequestID };
  return { ok: false, error: r.errorMessage || r.ResponseDescription || JSON.stringify(r) };
}
async function check(id) {
  const c = cfg();
  const q = await post(c, '/mpesa/stkpushquery/v1/query', { BusinessShortCode: c.shortcode, ...password(c), CheckoutRequestID: id });
  const code = String(q.ResultCode ?? q.errorCode ?? '');
  if (!('ResultCode' in q) || code === '4999' || code === '500.001.1001' || /processing/i.test(JSON.stringify(q))) return { state: 'waiting' };
  return { state: code === '0' ? 'paid' : 'failed', desc: q.ResultDesc || '' };
}
const info = () => ({ amount: +cfg().amount || 1, env: cfg().environment });

// Handles /api/info, /api/stk, /api/check. Returns true if it answered the request.
async function handle(req, res, u) {
  const json = (code, obj) => res.writeHead(code, { 'Content-Type': 'application/json' }).end(JSON.stringify(obj));
  if (u.pathname === '/api/info') { json(200, info()); return true; }
  if (u.pathname === '/api/stk' && req.method === 'POST') {
    let body = ''; for await (const ch of req) body += ch;
    let phone; try { phone = to254(JSON.parse(body || '{}').phone || ''); } catch { phone = null; }
    if (!phone) { json(400, { ok: false, error: "That doesn't look like a Safaricom number (e.g. 0712345678)" }); return true; }
    const r = await stkPush(phone);
    console.log(new Date().toLocaleTimeString(), 'M-Pesa', phone, r.ok ? 'prompt sent' : 'FAILED: ' + r.error);
    json(r.ok ? 200 : 502, { ...r, phone }); return true;
  }
  if (u.pathname === '/api/check') {
    const r = await check(u.searchParams.get('id') || '');
    if (r.state !== 'waiting') console.log(new Date().toLocaleTimeString(), 'M-Pesa', r.state.toUpperCase(), r.desc);
    json(200, r); return true;
  }
  return false;
}
module.exports = { handle, stkPush, check, to254, info };
