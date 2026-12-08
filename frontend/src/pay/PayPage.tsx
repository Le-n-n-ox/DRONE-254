import { useEffect, useState } from "react";

type Info = { amount: number; env: string };
type Stk = { ok: boolean; id?: string; phone?: string; error?: string };
type Check = { state: "waiting" | "paid" | "failed"; desc?: string };

export function PayPage() {
  const [phone, setPhone] = useState("");
  const [info, setInfo] = useState<Info | null>(null);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [cls, setCls] = useState("");

  useEffect(() => {
    fetch("/api/info")
      .then((response) => response.json())
      .then((data: Info) => {
        setInfo(data);
        setMessage(
          `Amount: KSh ${data.amount}${data.env === "sandbox" ? " · sandbox (test)" : ""}`,
        );
        setCls("wait");
      })
      .catch(() => {
        setMessage("Could not load payment info");
        setCls("bad");
      });
  }, []);

  const send = async (): Promise<void> => {
    if (busy) return;
    setBusy(true);
    setMessage("Sending prompt...");
    setCls("wait");
    try {
      const response = await fetch("/api/stk", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ phone }),
      });
      const data = (await response.json()) as Stk;
      if (!data.ok) throw new Error(data.error);
      setMessage(`Prompt sent to ${data.phone} - check your phone and enter your PIN`);
      for (let i = 0; i < 36; i++) {
        await new Promise((resolve) => setTimeout(resolve, 5000));
        const check = await fetch(
          `/api/check?id=${encodeURIComponent(data.id ?? "")}`,
        ).then((res) => res.json() as Promise<Check>);
        if (check.state === "paid") {
          setMessage("✅ Payment received!");
          setCls("ok");
          break;
        }
        if (check.state === "failed") {
          setMessage(`❌ Not paid: ${check.desc || "cancelled"}`);
          setCls("bad");
          break;
        }
        if (i === 35) {
          setMessage("No answer from the phone. Try again.");
          setCls("bad");
        }
      }
    } catch (error) {
      setMessage(`❌ ${error instanceof Error ? error.message : String(error)}`);
      setCls("bad");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="card">
      <h1>M-PESA</h1>
      <p>Enter phone number to get the payment prompt</p>
      <form
        id="f"
        onSubmit={(event) => {
          event.preventDefault();
          void send();
        }}
      >
        <input
          id="phone"
          type="tel"
          placeholder="0712 345 678"
          autoFocus
          required
          value={phone}
          onChange={(event) => setPhone(event.target.value)}
        />
        <button id="btn" type="submit" disabled={busy}>
          Send Prompt
        </button>
      </form>
      <div id="msg" className={cls}>
        {message}
      </div>
      {info ? <small>{`Amount: KSh ${info.amount}${info.env === "sandbox" ? " · sandbox (test)" : ""}`}</small> : null}
    </div>
  );
}
