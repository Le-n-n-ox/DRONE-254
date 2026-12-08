import { useEffect, useState } from "react";
import { apiGet, apiPost, type Info, type StkResponse, type CheckResponse } from "../api";
import type { GameApi } from "../game/Game";

export function MpesaPanel({ game }: { game: GameApi | null }) {
  const [phone, setPhone] = useState("");
  const [message, setMessage] = useState("");
  const [info, setInfo] = useState<Info | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let cancelled = false;
    apiGet<Info>("/api/info")
      .then((data) => {
        if (!cancelled) setInfo(data);
      })
      .catch(() => {
        if (!cancelled) setMessage("Open via start.bat to use M-Pesa");
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const say = (key: string, options?: { p?: number; cd?: number }): void => {
    game?.say(key, options);
  };

  const send = async (): Promise<void> => {
    if (busy) return;
    setBusy(true);
    setMessage("Sending prompt...");
    try {
      const response = await apiPost<StkResponse>("/api/stk", { phone });
      if (!response.ok) throw new Error(response.error);
      const sentTo = response.phone ?? phone;
      setMessage(`Prompt sent to ${sentTo} - enter PIN on phone`);
      say("mpSent", { p: 3, cd: 0 });
      for (let i = 0; i < 36; i++) {
        await new Promise((resolve) => setTimeout(resolve, 5000));
        const check = await apiGet<CheckResponse>(
          `/api/check?id=${encodeURIComponent(response.id ?? "")}`,
        );
        if (check.state === "paid") {
          setMessage("✅ Payment received!");
          say("mpPaid", { p: 3, cd: 0 });
          break;
        }
        if (check.state === "failed") {
          setMessage(`❌ Not paid: ${check.desc || "cancelled"}`);
          say("mpFail", { p: 3, cd: 0 });
          break;
        }
        if (i === 35) setMessage("No answer from phone. Try again.");
      }
    } catch (error) {
      const text = error instanceof Error ? error.message : String(error);
      setMessage(
        `❌ ${text === "Failed to fetch" ? "Server not running - open with start.bat" : text}`,
      );
    } finally {
      setBusy(false);
    }
  };

  return (
    <div
      id="mp"
      style={{
        margin: "6px 0",
        padding: "8px",
        background: "#1b7a2c",
        borderRadius: "6px",
        color: "#fff",
        fontSize: "13px",
      }}
    >
      <b>📱 M-PESA PROMPT</b>
      <br />
      <form
        onSubmit={(event) => {
          event.preventDefault();
          void send();
        }}
      >
        <input
          id="mpPhone"
          type="tel"
          placeholder="0712345678"
          value={phone}
          disabled={busy}
          style={{
            width: "120px",
            fontSize: "14px",
            padding: "3px",
            fontFamily: "inherit",
          }}
        />{" "}
        <button id="mpBtn" type="submit" disabled={busy} style={{ fontWeight: "bold" }}>
          Send Prompt
        </button>
      </form>
      <div id="mpMsg" style={{ marginTop: "4px", color: "#ffe680" }}>
        {message ||
          (info
            ? `KSh ${info.amount}${info.env === "sandbox" ? " (sandbox test)" : ""}`
            : "")}
      </div>
    </div>
  );
}