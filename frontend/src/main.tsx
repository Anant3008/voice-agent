import React, { useCallback, useEffect, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import { Button } from "./components/ui/button";
import "./style.css";

type Visit = {
  id: number;
  name: string;
  status: string;
  appliance: string;
  suppressed: boolean;
  slot_id: number | null;
  session: string | null;
};
type Slot = { id: number; name: string; starts: string };
type Case = {
  id: number;
  visit_id: number;
  urgent: boolean;
  session: string | null;
  reason: string;
  status: string;
};
type Board = {
  visits: Visit[];
  slots: Slot[];
  escalations: Case[];
  waitlist: { visit_id: number; status: string }[];
};
type EventRow = {
  id: number;
  kind: string;
  payload: {
    command?: string;
    body?: string;
    reply?: string;
    node?: string;
    closed?: boolean;
    kind?: string;
  };
};
const tabs = [
  "Appointments",
  "Technician schedule",
  "Waiting list",
  "Escalations",
] as const;
const root = "/api/v1";
const clock = (s: string) =>
  new Date(s).toLocaleTimeString("en-GB", {
    hour: "2-digit",
    minute: "2-digit",
    timeZone: "Asia/Kolkata",
  });
async function request(path: string, body?: unknown) {
  const res = await fetch(
    root + path,
    body === undefined
      ? {}
      : {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
        },
  );
  if (!res.ok) throw new Error((await res.json()).detail ?? "Request failed");
  return res.json();
}

function Desk() {
  const [board, setBoard] = useState<Board | null>(null),
    [tab, setTab] = useState<(typeof tabs)[number]>("Appointments");
  const [visit, setVisit] = useState<number | null>(null),
    [session, setSession] = useState(""),
    [events, setEvents] = useState<EventRow[]>([]);
  const [input, setInput] = useState(""),
    [busy, setBusy] = useState(false),
    [error, setError] = useState(""),
    [stream, setStream] = useState("");
  const refresh = useCallback(
    () =>
      request("/board")
        .then(setBoard)
        .catch((e) => setError(e.message)),
    [],
  );
  useEffect(() => {
    refresh();
    const id = setInterval(refresh, 5000);
    return () => clearInterval(id);
  }, [refresh]);
  useEffect(() => {
    setEvents([]);
    setBusy(false);
    if (!session) return;
    const source = new EventSource(root + "/sessions/" + session + "/events");
    source.onopen = () => setStream("Connected");
    source.onerror = () => setStream("Reconnecting");
    source.onmessage = (e) => {
      const row: EventRow = JSON.parse(e.data);
      setEvents((old) =>
        old.some((x) => x.id === row.id) ? old : [...old, row],
      );
      if (row.kind === "decision") {
        setBusy(false);
        refresh();
      }
    };
    return () => source.close();
  }, [session, refresh]);
  const selected = board?.visits.find((v) => v.id === visit);
  const closed = events.some((e) => e.payload.closed);
  const transcript = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (transcript.current)
      transcript.current.scrollTop = transcript.current.scrollHeight;
  }, [events]);
  const latestCommand = events.filter((e) => e.payload.command).at(-1)
    ?.payload.command;
  const executed = events
    .filter((e) => e.kind === "node" && e.payload.command === latestCommand)
    .map((e) => e.payload.node);
  async function start(v: Visit) {
    try {
      setError("");
      const result = await request("/visits/" + v.id + "/session", {});
      setVisit(v.id);
      setSession(result.session);
      setInput("");
    } catch (e) {
      setError(String(e));
    }
  }
  const retryTurn = useRef<{
    session: string;
    id: string;
    body: string;
    kind: string;
  } | null>(null);
  async function send(body: string, kind = "reply") {
    try {
      setError("");
      setBusy(true);
      let turn = retryTurn.current;
      if (
        !turn ||
        turn.session !== session ||
        turn.body !== body ||
        turn.kind !== kind
      ) {
        turn = { session, id: crypto.randomUUID(), body, kind };
        retryTurn.current = turn;
      }
      await request("/sessions/" + session + "/turns", {
        id: turn.id,
        body,
        kind,
      });
      retryTurn.current = null;
      setInput("");
    } catch (e) {
      setBusy(false);
      setError(String(e));
    }
  }
  async function resolve(id: number) {
    const note = window.prompt("Record the operator’s resolution");
    if (!note?.trim()) return;
    try {
      await request("/escalations/" + id + "/resolve", { note });
      await refresh();
    } catch (e) {
      setError(String(e));
    }
  }
  const slotFor = (v: Visit) => board?.slots.find((s) => s.id === v.slot_id);
  const canCall = (v: Visit) =>
    !v.suppressed &&
    !["cancelled", "human review", "waiting"].includes(v.status);
  return (
    <>
      <header>
        <strong className="brand">
          <span aria-hidden="true">∿</span> Shramii
        </strong>
        <span className="desk">Service operations</span>
        <a href="/docs">API docs ↗</a>
      </header>
      <main>
        <div className="title">
          <div>
            <p className="kicker">FIELD SERVICE</p>
            <h1>Dispatch desk</h1>
          </div>
          <p>
            {board?.slots[0] &&
              new Date(board.slots[0].starts).toLocaleDateString("en-IN", {
                day: "numeric",
                month: "long",
                year: "numeric",
                timeZone: "Asia/Kolkata",
              })}{" "}
            · IST
          </p>
        </div>
        {error && (
          <div role="alert">
            {error} <button onClick={() => setError("")}>Dismiss</button>
          </div>
        )}
        <nav aria-label="Operations">
          {tabs.map((t) => (
            <Button
              variant="ghost"
              key={t}
              aria-pressed={t === tab}
              onClick={() => setTab(t)}
            >
              {t}
            </Button>
          ))}
        </nav>
        <div className="work">
          <section>
            <h2>{tab}</h2>
            {!board ? (
              <p>Loading dispatch records…</p>
            ) : tab === "Appointments" ? (
              <div>
                {board.visits
                  .filter((v) => v.status !== "waiting")
                  .map((v) => (
                    <article
                      key={v.id}
                      className={visit === v.id ? "selected" : ""}
                    >
                      <b className="time">
                        {slotFor(v) ? clock(slotFor(v)!.starts) : "—"}
                      </b>
                      <div className="grow">
                        <strong>{v.name}</strong>
                        <small>{v.appliance}</small>
                      </div>
                      <span className="status">{v.status}</span>
                      <Button
                        variant="outline"
                        disabled={!canCall(v)}
                        onClick={() => start(v)}
                      >
                        Open call
                      </Button>
                    </article>
                  ))}
              </div>
            ) : tab === "Technician schedule" ? (
              board.slots.map((s) => (
                <article key={s.id}>
                  <b className="time">{clock(s.starts)}</b>
                  <strong className="grow">{s.name}</strong>
                  <span>
                    {board.visits.find((v) => v.slot_id === s.id)?.name ??
                      "Available"}
                  </span>
                </article>
              ))
            ) : tab === "Waiting list" ? (
              board.waitlist.map((w) => {
                const v = board.visits.find((v) => v.id === w.visit_id)!;
                return (
                  <article key={v.id}>
                    <div className="grow">
                      <strong>{v.name}</strong>
                      <small>{v.appliance}</small>
                    </div>
                    <span>{w.status}</span>
                    {w.status === "offered" && (
                      <Button onClick={() => start(v)}>Call about offer</Button>
                    )}
                  </article>
                );
              })
            ) : board.escalations.length ? (
              board.escalations.map((c) => (
                <article key={c.id}>
                  <div className="grow">
                    <strong>
                      {c.urgent ? "Urgent · " : ""}
                      {board.visits.find((v) => v.id === c.visit_id)?.name}
                    </strong>
                    <small>{c.reason}</small>
                  </div>
                  {c.session && (
                    <Button
                      variant="outline"
                      onClick={() => {
                        setVisit(c.visit_id);
                        setSession(c.session!);
                      }}
                    >
                      View call
                    </Button>
                  )}
                  {c.status === "open" ? (
                    <Button onClick={() => resolve(c.id)}>Resolve</Button>
                  ) : (
                    <span>Resolved</span>
                  )}
                </article>
              ))
            ) : (
              <p className="empty">No cases need operator review.</p>
            )}
          </section>
          <aside>
            <div className="callhead">
              <p className="kicker">CALL SIMULATOR</p>
              <h2>{selected?.name ?? "Call console"}</h2>
              <p>
                {selected
                  ? selected.appliance
                  : "Open an appointment to start a text call."}
              </p>
            </div>
            <div className="panel">
              <div className="pipeline">
                {["calling", "detail", "decision"].map((n) => (
                  <span key={n} data-active={executed.includes(n)}>
                    {n}
                  </span>
                ))}
              </div>
              <div
                ref={transcript}
                className="transcript"
                role="log"
                aria-label="Call transcript"
              >
                {events
                  .filter((e) =>
                    ["prompt", "customer", "decision"].includes(e.kind),
                  )
                  .map((e) => (
                    <div key={e.id}>
                      <small>
                        {e.kind === "customer" ? "Customer" : "Shramii"}
                      </small>
                      <p>{e.payload.reply || e.payload.body || "No answer"}</p>
                    </div>
                  ))}
              </div>
              {session && <small>{closed ? "Call ended" : stream}</small>}
              <form
                onSubmit={(e) => {
                  e.preventDefault();
                  if (input.trim()) send(input);
                }}
              >
                <label htmlFor="reply">Customer response</label>
                <textarea
                  id="reply"
                  disabled={!session || closed || busy}
                  value={input}
                  onChange={(e) => setInput(e.target.value)}
                  placeholder="Enter a key or type a reply…"
                />
                <div className="actions">
                  <Button
                    type="button"
                    variant="outline"
                    disabled={!session || busy || closed}
                    onClick={() => send("", "no_answer")}
                  >
                    No answer
                  </Button>
                  <Button
                    disabled={!session || closed || busy || !input.trim()}
                  >
                    Send reply
                  </Button>
                </div>
              </form>
            </div>
          </aside>
        </div>
      </main>
    </>
  );
}
createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <Desk />
  </React.StrictMode>,
);
