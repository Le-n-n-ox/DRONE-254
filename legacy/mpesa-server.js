// Basic M-Pesa STK push page: type a phone number -> the phone gets the PIN prompt.
// Run: node server.js   then open http://127.0.0.1:2541
const http = require('http'), fs = require('fs'), path = require('path'), mpesa = require('./mpesa');
const PORT = 2541;
http.createServer(async (req, res) => {
  const u = new URL(req.url, 'http://x');
  try {
    if (u.pathname === '/') {
      res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' }).end(fs.readFileSync(path.join(__dirname, 'index.html'))); return;
    }
    if (!(await mpesa.handle(req, res, u))) res.writeHead(404).end('not found');
  } catch (e) {
    console.error(e.message);
    res.writeHead(500, { 'Content-Type': 'application/json' }).end(JSON.stringify({ ok: false, error: e.message }));
  }
}).listen(PORT, '127.0.0.1', () => console.log(`M-Pesa prompt running -> http://127.0.0.1:${PORT}`));
