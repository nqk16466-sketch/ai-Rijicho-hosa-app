import { useEffect, useState } from "react";
import { api } from "./api.js";

const TABS = [
  { id: "archive", label: "議事録" },
  { id: "ask", label: "質問する" },
  { id: "meetmemo", label: "議事録づくり" },
  { id: "tasks", label: "対応事項" },
];

export default function App() {
  const [tab, setTab] = useState("archive");
  const [status, setStatus] = useState(null);
  const [statusError, setStatusError] = useState("");

  useEffect(() => {
    api.status().then(setStatus).catch(() => setStatusError("API サーバーに接続できません。起動しているか確認してください。"));
  }, []);

  return (
    <div className="app">
      <header>
        <h1>AI理事長</h1>
        {status?.public_demo ? (
          <p className="banner">
            公開デモ：AI は呼ばず、見本の結果を表示しています。取り込んだファイルはほかの人にも見え、サーバーの再起動で消えます。
            個人情報を含むファイルは入れないでください。
          </p>
        ) : status?.mode === "demo" && <p className="banner">デモモード：AI は呼ばず、見本の結果を表示しています（API キー未設定）</p>}
        {statusError && <p className="banner error">{statusError}</p>}
        <nav>
          {TABS.map((t) => (
            <button key={t.id} className={tab === t.id ? "active" : ""} onClick={() => setTab(t.id)}>
              {t.label}
            </button>
          ))}
        </nav>
      </header>
      <main>
        {tab === "archive" && <Archive />}
        {tab === "ask" && <Ask />}
        {tab === "meetmemo" && <MeetMemo onDone={() => setTab("tasks")} />}
        {tab === "tasks" && <Tasks mailReady={status?.mail} />}
      </main>
    </div>
  );
}

// ---------------------------------------------------------------- 共通

function useAsync() {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const run = async (fn) => {
    setBusy(true);
    setError("");
    try {
      return await fn();
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  };
  return { busy, error, run };
}

// 会議の分類（理事会・総会と、組合が設定で登録した会議。その他に分けた議事録があれば「その他」も）
// 議事録の欄から取り込まれた、議事録以外の文書の種類（サーバーの kind と表示名）
const OTHER_KINDS = { bylaws: "管理規約・細則", standard: "標準管理規約・参考資料", finance: "財政資料", estimate: "修繕見積書" };
const DEFAULT_MEETINGS = ["理事会", "総会"];
const MAX_CUSTOM_MEETINGS = 5;
function useMeetingNames() {
  const [names, setNames] = useState(DEFAULT_MEETINGS);
  useEffect(() => {
    api.meetingNames().then(setNames).catch(() => {});
  }, []);
  return names;
}

const ErrorText = ({ error }) => (error ? <p className="error">{error}</p> : null);

// ---------------------------------------------------------------- 課題2：議事録アーカイブ

function Archive() {
  const [list, setList] = useState([]);
  const [selected, setSelected] = useState(null);
  const [filter, setFilter] = useState("");
  const [meeting, setMeeting] = useState("");
  const [editing, setEditing] = useState(null);
  const [message, setMessage] = useState("");
  const names = useMeetingNames();
  const { busy, error, run } = useAsync();

  const load = () => run(async () => setList(await api.listMinutes()));
  useEffect(() => {
    load();
  }, []);

  const onUpload = (e) => {
    const files = [...e.target.files];
    e.target.value = "";
    setMessage("");
    run(async () => {
      let added = 0;
      const others = []; // 規約・見積書・財政資料など、議事録以外として登録されたもの
      const skipped = [];
      const failed = [];
      const notes = [];
      for (const [i, file] of files.entries()) {
        setMessage(`読み取り中… ${i + 1} / ${files.length} 件目：${file.name}`);
        try {
          const res = await api.importMinutes(file);
          if (res.duplicate) skipped.push(file.name);
          else if (res.kind !== "minutes") others.push(`${file.name} → ${OTHER_KINDS[res.kind]}`);
          else added += 1;
          if (res.note && res.kind === "minutes") notes.push(`${file.name}：${res.note}`);
        } catch (e) {
          failed.push(`${file.name}（${e.message}）`); // 1件失敗しても、残りは続ける
        }
      }
      setMessage([
        `${added} 件の議事録を取り込みました。`,
        others.length ? `議事録ではないため、種類を分けて登録：${others.join("、")}（「質問する」で確認できます）。` : "",
        skipped.length ? `取り込み済みのため ${skipped.length} 件を飛ばしました。` : "",
        failed.length ? `取り込めなかったファイル：${failed.join("、")}` : "",
        notes.length ? `（お知らせ：${notes.join("、")}）` : "",
      ].join(""));
      setList(await api.listMinutes());
    });
  };

  // 写真をまとめて1つの議事録にする：選んだ写真をファイル名の順に並べ、順番を確かめてから送る
  const [pages, setPages] = useState([]);
  const onPickPages = (e) => {
    const picked = [...e.target.files];
    e.target.value = "";
    setMessage("");
    const byName = (a, b) => a.name.localeCompare(b.name, "ja", { numeric: true });
    // 縮小表示（サムネイル）用に URL を作る。iPhone では名前がどれも image.jpg になることがあるため、見た目で順番を確かめられるようにする
    setPages((prev) => [...prev, ...picked.sort(byName).map((file) => ({ file, url: URL.createObjectURL(file) }))]);
  };
  const movePage = (i, d) =>
    setPages((prev) => {
      const next = [...prev];
      [next[i], next[i + d]] = [next[i + d], next[i]];
      return next;
    });
  const clearPages = () =>
    setPages((prev) => {
      prev.forEach((p) => URL.revokeObjectURL(p.url));
      return [];
    });
  const removePage = (i) =>
    setPages((prev) => {
      URL.revokeObjectURL(prev[i].url);
      return prev.filter((_, j) => j !== i);
    });
  const totalMB = pages.reduce((sum, p) => sum + p.file.size, 0) / 1024 / 1024;
  const importPages = () =>
    run(async () => {
      setMessage(`写真 ${pages.length} 枚を1つの議事録として読み取り中…`);
      const res = await api.importPages(pages.map((p) => p.file));
      setMessage(res.duplicate
        ? "同じ写真の組み合わせは取り込み済みのため、飛ばしました。"
        : `「${res.title}」として取り込みました。${res.note ? `（${res.note}）` : ""}`);
      clearPages();
      setList(await api.listMinutes());
    });

  const open = (id) => run(async () => setSelected(await api.getMinutes(id)));
  const reread = (id) => {
    if (!confirm("元のファイルを AI にもう一度読ませて、会議名・開催日・要約などを書き換えます。よろしいですか？（API の利用料がかかります）")) return;
    run(async () => {
      const doc = await api.rereadMinutes(id);
      if (doc.kind !== "minutes") {
        setSelected(null);
        setMessage(`議事録ではなかったため、「${doc.title}」を「${OTHER_KINDS[doc.kind]}」に移しました（「質問する」で確認できます）。`);
      } else {
        setSelected(doc);
        setMessage(`「${doc.title}」として読み取り直しました。${doc.note ? `（${doc.note}）` : ""}`);
      }
      setList(await api.listMinutes());
    });
  };
  const [moveKind, setMoveKind] = useState("bylaws");
  const moveTo = (id) => {
    const cost = moveKind === "estimate" ? "見積書は金額・内訳を AI で読み取ります（API の利用料がかかります）。" : "";
    if (!confirm(`この文書を議事録から「${OTHER_KINDS[moveKind]}」に移します。会議名・要約などは消えます（元のファイルは残ります）。${cost}よろしいですか？`)) return;
    run(async () => {
      const doc = await api.moveMinutes(id, moveKind);
      setSelected(null);
      setEditing(null);
      setMessage(`「${doc.title}」を「${OTHER_KINDS[doc.kind]}」に移しました（「質問する」で確認できます）。`);
      setList(await api.listMinutes());
    });
  };
  const registerFinance = (id) => {
    if (!confirm("この総会の議事録を AI でもう一度読み、承認された予算・決算の部分を財政資料に登録します（前に登録したものは作り直します）。よろしいですか？（API の利用料がかかります）")) return;
    run(async () => {
      const { count } = await api.registerFinance(id);
      setMessage(count ? `承認された予算・決算 ${count} 件を財政資料に登録しました（「質問する」の 5 で確認できます）。`
                       : "この議事録には、承認された予算・決算の議案が見つかりませんでした。");
    });
  };
  const remove = (id) => {
    if (!confirm("この議事録を削除しますか？（元に戻せません。総会の議事録なら、そこから財政資料に登録した予算・決算も消えます）")) return;
    run(async () => {
      await api.deleteDocument(id);
      setSelected(null);
      setList(await api.listMinutes());
    });
  };

  const keyword = filter.trim();
  const shown = keyword
    ? list.filter((m) => [m.title, m.meeting_name, m.summary, ...m.agenda, ...m.decisions].join(" ").includes(keyword))
    : list;
  // 会議名ごとに、理事会・総会・組合が登録した会議の順で並べる
  const order = [...names, ...new Set(list.map((m) => m.meeting_name).filter((n) => !names.includes(n)))];
  const groups = order
    .filter((name) => !meeting || name === meeting)
    .map((name) => [name, shown.filter((m) => m.meeting_name === name)])
    .filter(([, items]) => items.length > 0);
  const counts = Object.fromEntries(order.map((n) => [n, list.filter((m) => m.meeting_name === n).length]));

  const startEdit = () => setEditing({ meeting_name: selected.meeting_name, meeting_date: selected.meeting_date, title: selected.title });
  const saveEdit = () => run(async () => {
    setSelected(await api.editMinutes(selected.id, editing));
    setEditing(null);
    setList(await api.listMinutes());
  });

  return (
    <section>
      <div className="card">
        <h2>議事録を取り込む</h2>
        <p className="hint">Word・Excel の議事録、スキャンした PDF、紙の議事録をスマホで撮影した写真を選んでください。AI が会議名（理事会・総会など。会議の種類は「対応事項」→「5. 組合の設定」で追加できます）・開催日・議題を読み取り、会議ごとに日付順で整理します（複数選択できます。取り込み済みのファイルは飛ばします）。大きな PDF や写真は、自動で小さくしてから読み取ります。1つの議事録を何枚かに分けて撮影したときは、下の「まとめる」ボタンを使ってください。</p>
        <label className="file-button">
          {busy ? "読み取り中…" : "ファイルを選ぶ（Word・Excel・PDF・写真）"}
          <input type="file" multiple accept=".docx,.xlsx,.pdf,.jpg,.jpeg,.png,.webp,.heic,.heif,.txt,.md" onChange={onUpload} disabled={busy} hidden />
        </label>
        <label className="file-button secondary">
          {pages.length ? "写真を追加する" : "複数ページの写真を1つの議事録にまとめる"}
          <input type="file" multiple accept="image/*,.heic,.heif" onChange={onPickPages} disabled={busy} hidden />
        </label>
        {pages.length > 0 && (
          <div className="pages">
            <p className="hint">ページの順番を確かめてください（ファイル名の順に並べています。↑↓で入れ替えられます）。合計 {totalMB.toFixed(1)} MB</p>
            <ol>
              {pages.map(({ file, url }, i) => (
                <li key={url}>
                  <img className="thumb" src={url} alt="" onError={(e) => (e.currentTarget.style.visibility = "hidden")} />
                  <span className="page-name">{i + 1}ページ目<br /><small>{file.name}</small></span>
                  <button className="small secondary" onClick={() => movePage(i, -1)} disabled={busy || i === 0} aria-label="上へ">↑</button>
                  <button className="small secondary" onClick={() => movePage(i, 1)} disabled={busy || i === pages.length - 1} aria-label="下へ">↓</button>
                  <button className="small danger" onClick={() => removePage(i)} disabled={busy} aria-label="外す">×</button>
                </li>
              ))}
            </ol>
            {totalMB > 190 && <p className="error">合計が大きすぎます（200 MB まで）。枚数を減らしてください。</p>}
            <div className="actions">
              <button onClick={importPages} disabled={busy || totalMB > 190}>この順番で1つの議事録として取り込む（{pages.length} 枚）</button>
              <button className="secondary" onClick={clearPages} disabled={busy}>やめる</button>
            </div>
          </div>
        )}
        {message && <p className="hint">{message}</p>}
        <ErrorText error={error} />
      </div>

      <div className="toolbar">
        <input placeholder="キーワードで絞り込み（例：駐輪場）" value={filter} onChange={(e) => setFilter(e.target.value)} />
        <select className="meeting-filter" value={meeting} onChange={(e) => setMeeting(e.target.value)} aria-label="会議で絞り込み">
          <option value="">すべての会議（{list.length}）</option>
          {order.map((n) => <option key={n} value={n}>{n}（{counts[n]}）</option>)}
        </select>
        <a className="button secondary" href={api.excelUrl()}>Excel で出力</a>
      </div>

      {groups.length === 0 && <p className="hint">{list.length ? "当てはまる議事録がありません。" : "まだ議事録がありません。"}</p>}
      {groups.map(([name, items]) => (
        <div key={name} className="group">
          <h3>{name}（{items.length}件）</h3>
          <ul className="list">
            {items.map((m) => (
              <li key={m.id} onClick={() => open(m.id)}>
                <span className="date">{m.meeting_date || "日付不明"}</span>
                <span className="title">{m.title}</span>
              </li>
            ))}
          </ul>
        </div>
      ))}

      {selected && (
        <div className="modal" onClick={() => { setSelected(null); setEditing(null); }}>
          <div className="modal-body" onClick={(e) => e.stopPropagation()}>
            <h2>{selected.title}</h2>
            <p className="meta">{selected.meeting_name}／{selected.meeting_date || "日付不明"}
              {!editing && <button className="small secondary inline" onClick={startEdit} disabled={busy}>会議名・日付を直す</button>}</p>
            {editing && (
              <div className="edit-box">
                <div className="row">
                  <label>会議名
                    <select value={editing.meeting_name} onChange={(e) => setEditing({ ...editing, meeting_name: e.target.value })}>
                      {[...new Set([...names, "その他", editing.meeting_name])].map((n) => <option key={n}>{n}</option>)}
                    </select>
                  </label>
                  <label>開催日<input type="date" value={editing.meeting_date} onChange={(e) => setEditing({ ...editing, meeting_date: e.target.value })} /></label>
                </div>
                <label>表題<input value={editing.title} onChange={(e) => setEditing({ ...editing, title: e.target.value })} /></label>
                <div className="actions">
                  <button className="secondary" onClick={() => setEditing(null)} disabled={busy}>やめる</button>
                  <button onClick={saveEdit} disabled={busy || !editing.title.trim()}>保存する</button>
                </div>
              </div>
            )}
            <h4>要約</h4>
            <p>{selected.summary}</p>
            {selected.agenda.length > 0 && (<><h4>議題</h4><ul>{selected.agenda.map((a, i) => <li key={i}>{a}</li>)}</ul></>)}
            {selected.decisions.length > 0 && (<><h4>決定事項</h4><ul>{selected.decisions.map((a, i) => <li key={i}>{a}</li>)}</ul></>)}
            <h4>本文</h4>
            <pre className="fulltext">{selected.full_text}</pre>
            {selected.meeting_name === "総会" && (
              <div className="move-box">
                <span>総会で承認された予算・決算を、財政資料にも登録できます：</span>
                <button className="small secondary" onClick={() => registerFinance(selected.id)} disabled={busy}>予算・決算を財政資料に登録</button>
              </div>
            )}
            {selected.file_path && (
              <div className="move-box">
                <span>議事録ではないときは種類を変える：</span>
                <select value={moveKind} onChange={(e) => setMoveKind(e.target.value)} aria-label="移す先の種類">
                  {Object.entries(OTHER_KINDS).map(([k, label]) => <option key={k} value={k}>{label}</option>)}
                </select>
                <button className="small secondary" onClick={() => moveTo(selected.id)} disabled={busy}>移す</button>
              </div>
            )}
            <ErrorText error={error} />
            <div className="actions">
              {selected.file_path && <a className="button secondary" href={api.fileUrl(selected.id)} target="_blank" rel="noreferrer">元のファイルを開く</a>}
              {selected.file_path && <button className="secondary" onClick={() => reread(selected.id)} disabled={busy}>{busy ? "読み取り中…" : "読み取り直し"}</button>}
              <button className="danger" onClick={() => remove(selected.id)} disabled={busy}>削除</button>
              <button onClick={() => { setSelected(null); setEditing(null); }}>閉じる</button>
            </div>
          </div>
        </div>
      )}
    </section>
  );
}

// ---------------------------------------------------------------- 課題1：規約・議事録への質問

const ASK_MODES = [
  { id: "search", label: "1. 議事録を検索", hint: "キーワード・会議名・期間で過去の議事録を探します（AI は使わないので、すぐに結果が出ます）。" },
  { id: "decisions", label: "2. 過去の決議を確認", hint: "議事録から、質問に関係する決議を日付順に探し、経緯と今有効な決議をまとめます。",
    placeholder: "例：駐輪場の使用料について、これまでに何を決めましたか？" },
  { id: "estimates", label: "3. 修繕見積書を比較", hint: "同じ工事の見積書を取り込み、金額・工事範囲・条件の違いと確認すべき点をまとめます。" },
  { id: "rules", label: "4. 規約・法律を踏まえて相談",
    hint: "当組合の規約・細則、標準管理規約、過去の議事録をもとに、法令や一般常識との整合性も含めて答えます。",
    kinds: ["bylaws", "standard"], placeholder: "例：専有部分でペットを飼うには理事会の承認が必要ですか？過去に同じ議論はありましたか？" },
  { id: "finance", label: "5. 財政状況を踏まえて相談",
    hint: "決算書・予算書・長期修繕計画などの財政資料と、規約・議事録・見積書をもとに答えます。",
    kinds: ["finance"], placeholder: "例：今の修繕積立金で、来年度の大規模修繕工事をまかなえますか？" },
];

const KIND_LABELS = {
  bylaws: "当組合の管理規約・細則",
  standard: "標準管理規約・参考資料",
  finance: "財政資料（決算書・予算書・修繕積立金の残高・長期修繕計画など）",
};
const ACCEPT = ".pdf,.docx,.xlsx,.jpg,.jpeg,.png,.webp,.heic,.heif,.txt,.md";
const yen = (n) => (n ? `${n.toLocaleString()} 円` : "不明");

function Ask() {
  const [mode, setMode] = useState("search");
  const current = ASK_MODES.find((m) => m.id === mode);
  return (
    <section>
      <div className="modes">
        {ASK_MODES.map((m) => (
          <button key={m.id} className={m.id === mode ? "" : "secondary"} onClick={() => setMode(m.id)}>{m.label}</button>
        ))}
      </div>
      <p className="hint">{current.hint}</p>
      {mode === "search" && <MinutesSearch />}
      {mode === "estimates" && <Estimates />}
      {current.kinds && <References kinds={current.kinds} />}
      {["decisions", "rules", "finance"].includes(mode) && <AskForm key={mode} mode={current} />}
      <p className="hint">AI の回答は参考情報です。法的な判断が必要な場合は、マンション管理士や弁護士に確認してください。</p>
    </section>
  );
}

// 1. 議事録を検索（AI を使わない）
function MinutesSearch() {
  const [form, setForm] = useState({ q: "", meeting_name: "", date_from: "", date_to: "" });
  const names = useMeetingNames();
  const [results, setResults] = useState(null);
  const [opened, setOpened] = useState(null);
  const { busy, error, run } = useAsync();
  const set = (key) => (e) => setForm({ ...form, [key]: e.target.value });
  const submit = (e) => {
    e.preventDefault();
    setOpened(null);
    run(async () => setResults(await api.searchMinutes(form)));
  };
  return (
    <>
      <form className="card" onSubmit={submit}>
        <label>キーワード（空白で区切ると、すべてを含むものを探します）
          <input value={form.q} onChange={set("q")} placeholder="例：駐輪場 使用料" />
        </label>
        <div className="row">
          <label>会議名
            <select value={form.meeting_name} onChange={set("meeting_name")}>
              <option value="">すべて</option>
              {names.map((n) => <option key={n}>{n}</option>)}
            </select>
          </label>
        </div>
        <div className="row">
          <label>開催日（から）<input type="date" value={form.date_from} onChange={set("date_from")} /></label>
          <label>開催日（まで）<input type="date" value={form.date_to} onChange={set("date_to")} /></label>
        </div>
        <button type="submit" disabled={busy}>{busy ? "検索中…" : "検索する"}</button>
        <ErrorText error={error} />
      </form>
      {results && (
        <div className="card">
          <h2>検索結果（{results.length}件）</h2>
          {results.length === 0 && <p className="hint">見つかりませんでした。言葉を変えるか、条件を減らしてください。</p>}
          <ul className="list results">
            {results.map((r) => (
              <li key={r.id} onClick={() => setOpened(opened === r.id ? null : r.id)}>
                <div>
                  <span className="date">{r.meeting_date || "日付不明"}</span>　{r.meeting_name}／<strong>{r.title}</strong>
                </div>
                {r.snippet && <div className="snippet">{r.snippet}</div>}
                {opened === r.id && (
                  <div className="detail" onClick={(e) => e.stopPropagation()}>
                    <p>{r.summary}</p>
                    {r.decisions.length > 0 && (<><h4>決定事項</h4><ul>{r.decisions.map((d, i) => <li key={i}>{d}</li>)}</ul></>)}
                    {r.file_path && <a className="button secondary" href={api.fileUrl(r.id)} target="_blank" rel="noreferrer">元のファイルを開く</a>}
                  </div>
                )}
              </li>
            ))}
          </ul>
        </div>
      )}
    </>
  );
}

// 4・5 の根拠にする資料の登録
function References({ kinds }) {
  const [refs, setRefs] = useState({});
  const [settings, setSettings] = useSettings();
  const [typeSaved, setTypeSaved] = useState(false);
  const { busy, error, run } = useAsync();
  // 標準管理規約の型は選んだらすぐ保存する（ほかの設定はそのまま）
  const changeType = (e) => {
    const standard_type = e.target.value;
    setTypeSaved(false);
    run(async () => {
      setSettings(await api.saveSettings({ ...settings, standard_type }));
      setTypeSaved(true);
    });
  };
  const standard = settings?.standard_types?.find((t) => t.type === settings.standard_type);
  const load = async () => setRefs(await api.listReferences());
  useEffect(() => {
    run(load);
  }, []);
  const onUpload = (kind) => (e) => {
    const files = [...e.target.files];
    e.target.value = "";
    run(async () => {
      for (const f of files) await api.addReference(f, kind);
      await load();
    });
  };
  const remove = (doc) => {
    if (!confirm(`「${doc.title}」を削除しますか？`)) return;
    run(async () => {
      await api.deleteDocument(doc.id);
      await load();
    });
  };
  return (
    <div className="card">
      <h2>根拠にする資料</h2>
      {kinds.map((kind) => (
        <div key={kind} className="ref-group">
          <h4>{KIND_LABELS[kind]}</h4>
          {kind === "standard" && settings && (
            <div className="standard-type">
              <label>下の欄からマンションのタイプを選択して下さい。
                <select value={settings.standard_type} onChange={changeType} disabled={busy}>
                  {(settings.standard_types ?? []).map((t) => <option key={t.type} value={t.type}>{t.name}</option>)}
                </select>
              </label>
              <p className="hint">単棟型：1棟だけのマンション／団地型：複数の棟がある団地／複合用途型：店舗や事務所が入っているマンション。
                {standard && `版：${standard.version}。`}{typeSaved && "型を保存しました。"}</p>
              <p className="hint">国土交通省の標準管理規約（コメント付き）と、区分所有法・マンション管理適正化法（現行の条文）はアプリに入っているので、登録は不要です。その他の参考資料（国の指針や手引きなど）は、下から登録できます。</p>
            </div>
          )}
          {(refs[kind] ?? []).length === 0 ? <p className="hint">{kind === "standard" ? "その他の参考資料は、まだ登録されていません。" : "まだ登録されていません。"}</p> : (
            <ul className="refs">
              {refs[kind].map((d) => (
                <li key={d.id}>
                  <span className="ref-title">
                    {d.file_path ? <a href={api.fileUrl(d.id)} target="_blank" rel="noreferrer">{d.title}</a> : d.title}
                    {d.details?.source_minutes_id && <span className="badge">総会議事録から</span>}
                    {d.details?.approved_by?.length > 0 && (
                      <span className="badge ok">総会で承認済み（{d.details.approved_by.map((a) => `${a.meeting_date} ${a.meeting_title}`).join("、")}）</span>
                    )}
                  </span>
                  <button className="small danger" onClick={() => remove(d)} disabled={busy} aria-label="削除">×</button>
                </li>
              ))}
            </ul>
          )}
          <label className="file-button secondary">
            {busy ? "登録中…" : "登録する（PDF・Word・Excel・写真）"}
            <input type="file" multiple accept={ACCEPT} onChange={onUpload(kind)} disabled={busy} hidden />
          </label>
        </div>
      ))}
      <ErrorText error={error} />
    </div>
  );
}

// 2・4・5 の質問と回答
function AskForm({ mode }) {
  const [question, setQuestion] = useState("");
  const [answer, setAnswer] = useState(null);
  const { busy, error, run } = useAsync();
  const ask = (deep) => run(async () => setAnswer({ ...(await api.ask(question, mode.id, deep)), deep }));
  const submit = (e) => {
    e.preventDefault();
    ask(false);
  };
  return (
    <>
      <form className="card" onSubmit={submit}>
        <h2>質問する</h2>
        <textarea rows={4} value={question} onChange={(e) => setQuestion(e.target.value)} placeholder={mode.placeholder} />
        <div className="actions">
          <button type="button" className="secondary" onClick={() => ask(true)} disabled={busy || !question.trim()}
            title="高性能な AI で、時間をかけて検討します（質問2回分として数えます）">詳しく検討</button>
          <button type="submit" disabled={busy || !question.trim()}>{busy ? "回答を作成中…" : "質問する"}</button>
        </div>
        <p className="hint">「詳しく検討」を使うと難しい判断（規約の解釈・法的な問題など）として、高性能な AI が答えます（AI の利用料がふつうの質問の約2倍かかるため、質問2回分として数えます）。</p>
        <ErrorText error={error} />
      </form>
      {answer && (
        <div className="card answer">
          <h2>回答</h2>
          <p className="hint">以下の資料 {answer.sources} 件をもとに回答しました{answer.deep ? "（詳しく検討）" : ""}。</p>
          {answer.minutes?.standard && (
            <details className="used-minutes">
              <summary>{answer.minutes.standard.title}（{answer.minutes.standard.version}）から {answer.minutes.standard.articles.length} か所を使いました</summary>
              <ul>{answer.minutes.standard.articles.map((t, i) => <li key={i}>{t}</li>)}</ul>
              <p className="hint">出典：国土交通省ホームページ。国が示すひな形で、この組合の規約そのものではありません。</p>
            </details>
          )}
          {answer.minutes?.laws?.map((law) => (
            <details key={law.id} className="used-minutes">
              <summary>{law.title}（{law.version}）から {law.articles.length} 条を使いました</summary>
              <ul>{law.articles.map((t, i) => <li key={i}>{t}</li>)}</ul>
              <p className="hint">出典：e-Gov 法令検索（デジタル庁）</p>
            </details>
          ))}
          {answer.minutes && answer.minutes.total > 0 && (
            <details className="used-minutes">
              <summary>議事録 全 {answer.minutes.total} 件のうち、関係しそうな {answer.minutes.full.length} 件の本文
                {answer.minutes.decisions > 0 && `と ${answer.minutes.decisions} 件の決定事項`}を使いました</summary>
              <ul>{answer.minutes.full.map((t, i) => <li key={i}>{t}</li>)}</ul>
              {answer.minutes.terms.length > 0 && <p className="hint">探した言葉：{answer.minutes.terms.join("、")}</p>}
            </details>
          )}
          <pre className="fulltext">{answer.text}</pre>
          {answer.citations.length > 0 && (
            <>
              <h4>根拠（引用元）</h4>
              <ul className="citations">
                {answer.citations.map((c, i) => (
                  <li key={i}><strong>{c.document_title}</strong><br /><q>{c.cited_text}</q></li>
                ))}
              </ul>
            </>
          )}
        </div>
      )}
    </>
  );
}

// 3. 修繕見積書を比較
function Estimates() {
  const [list, setList] = useState([]);
  const [project, setProject] = useState("");
  const [checked, setChecked] = useState([]);
  const [viewpoint, setViewpoint] = useState("");
  const [result, setResult] = useState("");
  const [message, setMessage] = useState("");
  const { busy, error, run } = useAsync();
  const load = async () => setList(await api.listEstimates());
  useEffect(() => {
    run(load);
  }, []);

  const projects = [...new Set(list.map((e) => e.meeting_name))];
  const onUpload = (e) => {
    const files = [...e.target.files];
    e.target.value = "";
    setMessage("");
    run(async () => {
      const done = [];
      for (const [i, f] of files.entries()) {
        setMessage(`読み取り中… ${i + 1} / ${files.length} 件目：${f.name}`);
        const res = await api.addEstimate(f, project);
        done.push(res.duplicate ? `${f.name}（取り込み済み）` : `${res.title}：${yen(res.details.total_with_tax)}`);
      }
      setMessage(`取り込みました：${done.join("、")}`);
      await load();
    });
  };
  const toggle = (id) => setChecked((prev) => (prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]));
  const selectProject = (name) => setChecked(list.filter((e) => e.meeting_name === name).map((e) => e.id));
  const compare = () => run(async () => setResult((await api.compareEstimates(checked, viewpoint)).text));
  const remove = (doc) => {
    if (!confirm(`「${doc.title}」の見積書を削除しますか？`)) return;
    run(async () => {
      await api.deleteDocument(doc.id);
      setChecked((prev) => prev.filter((x) => x !== doc.id));
      await load();
    });
  };
  const chosen = list.filter((e) => checked.includes(e.id));

  return (
    <>
      <div className="card">
        <h2>見積書を取り込む</h2>
        <label>工事名（同じ工事の見積書は、同じ工事名にそろえてください）
          <input list="projects" value={project} onChange={(e) => setProject(e.target.value)} placeholder="例：大規模修繕工事（空欄なら AI が読み取ります）" />
          <datalist id="projects">{projects.map((p) => <option key={p} value={p} />)}</datalist>
        </label>
        <label className="file-button">
          {busy ? "処理中…" : "見積書を選ぶ（PDF・Excel・Word・写真、複数可）"}
          <input type="file" multiple accept={ACCEPT} onChange={onUpload} disabled={busy} hidden />
        </label>
        {message && <p className="hint">{message}</p>}
      </div>

      {projects.map((name) => {
        const items = list.filter((e) => e.meeting_name === name)
          .sort((a, b) => (a.details.total_with_tax || Infinity) - (b.details.total_with_tax || Infinity));
        return (
          <div key={name} className="group">
            <h3>{name}（{items.length}件）
              <button className="small secondary" onClick={() => selectProject(name)} disabled={busy}>この工事を全部選ぶ</button>
            </h3>
            <ul className="list estimates">
              {items.map((e) => (
                <li key={e.id}>
                  <input type="checkbox" checked={checked.includes(e.id)} onChange={() => toggle(e.id)} aria-label={`${e.title}を選ぶ`} />
                  <div className="estimate-body" onClick={() => toggle(e.id)}>
                    <div><strong>{e.title}</strong>　税込 {yen(e.details.total_with_tax)}</div>
                    <div className="meta">見積日 {e.meeting_date || "不明"}／工期 {e.details.period || "不明"}／保証 {e.details.warranty || "不明"}</div>
                    {e.details.exclusions && <div className="meta">別途：{e.details.exclusions}</div>}
                  </div>
                  <a className="button small secondary" href={api.fileUrl(e.id)} target="_blank" rel="noreferrer">元</a>
                  <button className="small danger" onClick={() => remove(e)} disabled={busy} aria-label="削除">×</button>
                </li>
              ))}
            </ul>
          </div>
        );
      })}
      {list.length === 0 && <p className="hint">まだ見積書がありません。</p>}

      {list.length > 0 && (
        <div className="card">
          <h2>比べる（{chosen.length}件を選択中）</h2>
          <label>特に見てほしい点（任意）
            <textarea rows={2} value={viewpoint} onChange={(e) => setViewpoint(e.target.value)} placeholder="例：足場代と保証期間の違い、追加費用が出そうなところ" />
          </label>
          <button onClick={compare} disabled={busy || chosen.length < 2}>{busy ? "比較中…" : "選んだ見積書を比べる"}</button>
          {chosen.length < 2 && <p className="hint">2件以上選んでください。</p>}
        </div>
      )}
      <ErrorText error={error} />
      {result && (
        <div className="card answer">
          <h2>比較結果</h2>
          <pre className="fulltext">{result}</pre>
          <p className="hint">見積書の一覧は「議事録」タブの「Excel で出力」にも入ります。</p>
        </div>
      )}
    </>
  );
}

// ---------------------------------------------------------------- 課題3：MeetMemo

function MeetMemo({ onDone }) {
  const today = new Date().toISOString().slice(0, 10);
  const [form, setForm] = useState({ meeting_name: "理事会", meeting_date: today, members: "", transcript: "" });
  // 登録していない会議（委員会など）の議事録案も作れるよう、「その他」はいつも選べるようにする
  const names = [...useMeetingNames().filter((n) => n !== "その他"), "その他"];
  const [result, setResult] = useState(null);
  const [drafts, setDrafts] = useState([]);
  const [selected, setSelected] = useState(null);
  const { busy, error, run } = useAsync();
  const set = (key) => (e) => setForm({ ...form, [key]: e.target.value });

  useEffect(() => {
    run(async () => setDrafts(await api.listDrafts()));
  }, []);
  const open = (id) => run(async () => setSelected(await api.getDraft(id)));
  const remove = (id) => {
    if (!confirm("この議事録案を削除しますか？（この議事録案の対応事項も消えます。元に戻せません）")) return;
    run(async () => {
      await api.deleteDocument(id);
      setSelected(null);
      setDrafts(await api.listDrafts());
    });
  };

  const onTextFile = async (e) => {
    const file = e.target.files[0];
    e.target.value = "";
    if (file) setForm({ ...form, transcript: await file.text() });
  };

  const submit = (e) => {
    e.preventDefault();
    // 「名前, メールアドレス」を1行に1人
    const members = form.members.split("\n").map((line) => line.split(/[,，]/).map((s) => s.trim()))
      .filter(([name]) => name).map(([name, email = ""]) => ({ name, email }));
    run(async () => {
      setResult(await api.meetmemo({ ...form, members }));
      setDrafts(await api.listDrafts());
    });
  };

  return (
    <section>
      <form className="card" onSubmit={submit}>
        <h2>会議の文字起こしから議事録案を作る</h2>
        <p className="hint">スマホの録音アプリの文字起こし機能などで作ったテキストを貼り付けてください。AI が理事会の書式で議事録案（下書き）を作り、決まった対応事項を担当者ごとに整理します。議事録案は「議事録」には入りません。理事長を含む3名で確認し、署名人の署名をもらった議事録を「議事録」タブで取り込んでください。</p>
        <div className="row">
          <label>会議名
            <select value={form.meeting_name} onChange={set("meeting_name")}>{names.map((n) => <option key={n}>{n}</option>)}</select>
          </label>
          <label>開催日<input type="date" value={form.meeting_date} onChange={set("meeting_date")} required /></label>
        </div>
        <label>参加者（1行に1人。「名前, メールアドレス」と書くと、対応事項をメールで通知できます）
          <textarea rows={3} value={form.members} onChange={set("members")} placeholder={"山田太郎, yamada@example.com\n佐藤花子"} />
        </label>
        <label>文字起こし
          <textarea rows={8} value={form.transcript} onChange={set("transcript")} required />
        </label>
        <label className="file-button secondary">
          テキストファイルから読み込む
          <input type="file" accept=".txt,.md" onChange={onTextFile} hidden />
        </label>
        <button type="submit" disabled={busy || !form.transcript.trim()}>{busy ? "議事録案を作成中…" : "議事録案と対応事項を作る"}</button>
        <ErrorText error={error} />
      </form>

      {result && (
        <div className="card answer">
          <h2>{result.document.title}</h2>
          <pre className="fulltext">{result.document.full_text}</pre>
          <h4>対応事項（{result.tasks.length}件）</h4>
          <ul>{result.tasks.map((t) => <li key={t.id}>{t.assignee}：{t.description}（期限 {t.due_date || "未定"}）</li>)}</ul>
          <p className="hint">下の「議事録案（確認・署名待ち）」に保存しました。Word で出力して確認・修正し、署名をもらってください。</p>
          <div className="actions">
            <a className="button secondary" href={api.docxUrl(result.document.id)}>Word で出力</a>
            <button onClick={onDone}>対応事項を確認・通知する</button>
          </div>
        </div>
      )}

      <div className="group">
        <h3>議事録案（確認・署名待ち）{drafts.length}件</h3>
        {drafts.length === 0 && <p className="hint">まだありません。</p>}
        <ul className="list">
          {drafts.map((d) => (
            <li key={d.id} onClick={() => open(d.id)}>
              <span className="date">{d.meeting_date || "日付不明"}</span>
              <span className="title">{d.title}</span>
              <span className="tag">案</span>
            </li>
          ))}
        </ul>
      </div>

      {selected && (
        <div className="modal" onClick={() => setSelected(null)}>
          <div className="modal-body" onClick={(e) => e.stopPropagation()}>
            <h2>{selected.title}<span className="tag">議事録案</span></h2>
            <p className="meta">{selected.meeting_name}／{selected.meeting_date || "日付不明"}</p>
            <p className="hint">確認前の下書きです。署名済みの議事録は「議事録」タブで取り込んでください。</p>
            <pre className="fulltext">{selected.full_text}</pre>
            <ErrorText error={error} />
            <div className="actions">
              <a className="button secondary" href={api.docxUrl(selected.id)}>Word で出力</a>
              <button className="danger" onClick={() => remove(selected.id)} disabled={busy}>削除</button>
              <button onClick={() => setSelected(null)}>閉じる</button>
            </div>
          </div>
        </div>
      )}
    </section>
  );
}

// ---------------------------------------------------------------- 対応事項

// 対応事項の画面の中の切り替え（「質問する」と同じ形）。よく使う一覧を最初に出す
const TASK_MODES = [
  { id: "list", label: "1. 対応事項の一覧", hint: "理事会で決まった、まだ終わっていない対応事項を期限の近い順に表示しています。終わったらチェックを付けてください。" },
  { id: "check", label: "2. 進捗を確認", hint: "未完了の対応事項を、担当者ごとに1通にまとめて進み具合を尋ねます。" },
  { id: "next", label: "3. 次回の議案書・予算案", hint: "開催日を入れると、AI が議案書の案を作り、準備の対応事項を登録します。総会は予算案も作ります。" },
  { id: "handover", label: "4. 引継ぎ", hint: "次の理事長に伝えたいことを書き留め、役員の交代時に引継ぎ書を作ります。" },
  { id: "settings", label: "5. 組合の設定", hint: "会議の種類と、総会・理事会の段取り（何週間前に何をするか）を設定します。" },
];

function Tasks({ mailReady }) {
  const [mode, setMode] = useState("list");
  const current = TASK_MODES.find((m) => m.id === mode);
  const [tasks, setTasks] = useState([]);
  const [preview, setPreview] = useState(null);
  const [settings, setSettings] = useSettings();
  const { error, run } = useAsync();

  const load = async () => setTasks(await api.listTasks());
  useEffect(() => {
    run(load);
  }, []);

  const toggle = (t) => run(async () => {
    await api.updateTask(t.id, { status: t.status === "done" ? "open" : "done" });
    await load();
  });

  const notify = (t) => {
    if (mailReady && t.email && !confirm(`${t.assignee}（${t.email}）にメールで通知しますか？`)) return;
    run(async () => {
      setPreview(await api.notifyTask(t.id));
      await load();
    });
  };

  const editProgress = (t) => {
    const text = prompt(`「${t.description}」の進み具合のメモ`, t.progress);
    if (text === null) return;
    run(async () => {
      await api.updateTask(t.id, { progress: text, checked: true });
      await load();
    });
  };

  return (
    <section>
      <div className="modes">
        {TASK_MODES.map((m) => (
          <button key={m.id} className={m.id === mode ? "" : "secondary"} onClick={() => setMode(m.id)}>{m.label}</button>
        ))}
      </div>
      <p className="hint">{current.hint}</p>
      <ErrorText error={error} />

      {mode === "check" && <ProgressCheck tasks={tasks} mailReady={mailReady} onChanged={() => run(load)} />}
      {mode === "next" && <NextMeeting onCreated={() => run(load)} settings={settings} />}
      {mode === "handover" && <Handover />}
      {mode === "settings" && <SettingsCard settings={settings} onSaved={setSettings} />}

      {mode === "list" && <>
      <div className="toolbar">
        <span className="hint">{tasks.length > 0 && `未完了 ${tasks.filter((t) => t.status !== "done").length} 件`}</span>
        <a className="button secondary" href={api.excelUrl()}>Excel で出力</a>
      </div>
      {tasks.length === 0 && <p className="hint">対応事項はまだありません。「議事録づくり」で議事録案を作ると、ここに追加されます。</p>}
      {tasks.length > 0 && tasks.every((t) => t.status === "done") && <p className="all-done">すべての対応事項が完了しています。</p>}
      <ul className="tasks">
        {tasks.map((t) => (
          <li key={t.id} className={t.status === "done" ? "done" : ""}>
            <input type="checkbox" checked={t.status === "done"} onChange={() => toggle(t)} />
            <div className="task-body">
              <div>{t.description}</div>
              <div className="meta">担当：{t.assignee}／期限：{t.due_date || "未定"}／{t.meeting_title}
                {t.notified_at && `／通知済み ${t.notified_at.slice(0, 10)}`}
                {t.checked_at && `／進捗確認 ${t.checked_at.slice(0, 10)}`}</div>
              {t.progress && <div className="progress">進捗：{t.progress}</div>}
            </div>
            <div className="task-actions">
              <button className="small secondary" onClick={() => notify(t)}>通知</button>
              <button className="small secondary" onClick={() => editProgress(t)}>進捗</button>
            </div>
          </li>
        ))}
      </ul>
      </>}

      {preview && <MailPreview preview={preview} onClose={() => setPreview(null)} />}
    </section>
  );
}

function MailPreview({ preview, onClose, extra }) {
  return (
    <div className="modal" onClick={onClose}>
      <div className="modal-body" onClick={(e) => e.stopPropagation()}>
        <h2>{preview.sent ? "送信しました" : "文面（未送信）"}</h2>
        {preview.reason && <p className="banner">{preview.reason}</p>}
        <p><strong>件名：</strong>{preview.subject}</p>
        <pre className="fulltext">{preview.body}</pre>
        <div className="actions">
          {!preview.sent && navigator.clipboard && (
            <button className="secondary" onClick={() => navigator.clipboard.writeText(`${preview.subject}\n\n${preview.body}`)}>文面をコピー</button>
          )}
          {extra}
          <button onClick={onClose}>閉じる</button>
        </div>
      </div>
    </div>
  );
}

// AI が作った下書き（議案書案・引継ぎ書）を開く
function AiDocModal({ doc, onClose, onDelete, busy }) {
  return (
    <div className="modal" onClick={onClose}>
      <div className="modal-body" onClick={(e) => e.stopPropagation()}>
        <h2>{doc.title}<span className="tag">案</span></h2>
        {doc.meeting_date && <p className="meta">{doc.meeting_name}／{doc.meeting_date}</p>}
        <p className="hint">AI が作った下書きです。{doc.kind === "budget" ? "Excel" : "Word"} で出力して、確認・修正してから使ってください。</p>
        <pre className="fulltext">{doc.full_text}</pre>
        <div className="actions">
          {doc.kind === "budget"
            ? <a className="button secondary" href={api.xlsxUrl(doc.id)}>Excel で出力</a>
            : <a className="button secondary" href={api.docxUrl(doc.id)}>Word で出力</a>}
          <button className="danger" onClick={() => onDelete(doc)} disabled={busy}>削除</button>
          <button onClick={onClose}>閉じる</button>
        </div>
      </div>
    </div>
  );
}

// 日付の計算（YYYY-MM-DD の文字列で扱う）
const weeksBefore = (iso, weeks) => {
  const d = new Date(`${iso}T00:00:00Z`);
  d.setUTCDate(d.getUTCDate() - weeks * 7);
  return d.toISOString().slice(0, 10);
};
const fiscalYearOf = (iso, startMonth) => {
  const [y, m] = iso.split("-").map(Number);
  return m >= startMonth ? y : y - 1;
};
const fiscalLabel = (year, start) => {
  const end = start - 1 || 12;
  return `${year}年度（${year}年${start}月〜${start > 1 ? year + 1 : year}年${end}月）`;
};

// 組合ごとの設定を読む（会計年度・総会の段取り）
function useSettings() {
  const [settings, setSettings] = useState(null);
  useEffect(() => {
    api.getSettings().then(setSettings).catch(() => {});
  }, []);
  return [settings, setSettings];
}

// 次回の議案書（案）：理事会・その他の会議は配布の期限、総会は予算案も作って段取りごとの対応事項にする
function NextMeeting({ onCreated, settings }) {
  const [form, setForm] = useState({ meeting_name: "理事会", meeting_date: "", assignee: "理事長", email: "", budget_year: "" });
  const [docs, setDocs] = useState([]);
  const names = useMeetingNames().filter((n) => n !== "その他");
  const [opened, setOpened] = useState(null);
  const { busy, error, run } = useAsync();
  const set = (key) => (e) => setForm({ ...form, [key]: e.target.value });
  const load = async () => {
    const [agendas, budgets] = await Promise.all([api.listAgendas(), api.listBudgets()]);
    setDocs([...agendas, ...budgets].sort((a, b) => b.meeting_date.localeCompare(a.meeting_date) || b.id - a.id));
  };
  useEffect(() => {
    run(load);
  }, []);

  const isGeneral = form.meeting_name === "総会";
  const date = form.meeting_date;
  const st = settings;
  const autoYear = date && st ? fiscalYearOf(date, st.fiscal_start_month) : null;
  const budgetYear = Number(form.budget_year) || autoYear;
  const steps = date && st ? (isGeneral ? [
    ["予算案・議案書を作る（確認・修正）", st.gm_prepare_weeks],
    ["理事会で承認", st.gm_approve_weeks],
    ["監事の監査", st.gm_audit_weeks],
    ["招集通知・議案書の配布", st.gm_distribute_weeks],
  ] : [["議案書の確認・配布", st.board_distribute_weeks]]).map(([label, w]) => [label, w, weeksBefore(date, w)]) : [];
  const today = new Date().toISOString().slice(0, 10);

  const submit = (e) => {
    e.preventDefault();
    run(async () => {
      const res = await api.nextMeeting({ ...form, budget_year: isGeneral ? budgetYear : null });
      setOpened(res.document);
      await load();
      onCreated();
    });
  };
  const remove = (doc) => {
    const what = doc.kind === "budget" ? "この予算案" : "この議案書（案）（準備の対応事項も消えます）";
    if (!confirm(`${what}を削除しますか？`)) return;
    run(async () => {
      await api.deleteDocument(doc.id);
      setOpened(null);
      await load();
      onCreated();
    });
  };
  return (
    <>
    <form className="card" onSubmit={submit}>
      <h2>次回の議案書・予算案</h2>
      <p className="hint">
        開催日を入れると、継続審議の件・未完了の作業・前回の決議などをもとに AI が議案書の案を作り、準備の対応事項を登録します。
        総会のときは、財政資料（「質問する」の 5 で登録）・見積書・議事録をもとに予算案も作ります。
      </p>
      <div className="row">
        <label>会議名
          <select value={form.meeting_name} onChange={set("meeting_name")}>{names.map((n) => <option key={n}>{n}</option>)}</select>
        </label>
        <label>開催日<input type="date" value={form.meeting_date} onChange={set("meeting_date")} required /></label>
      </div>
      {isGeneral && autoYear && (
        <label>予算案の対象年度
          <select value={budgetYear} onChange={set("budget_year")}>
            {[autoYear - 1, autoYear, autoYear + 1].map((y) => <option key={y} value={y}>{fiscalLabel(y, st.fiscal_start_month)}</option>)}
          </select>
        </label>
      )}
      <div className="row">
        <label>準備の担当<input value={form.assignee} onChange={set("assignee")} /></label>
        <label>担当のメール（任意）<input type="email" value={form.email} onChange={set("email")} /></label>
      </div>
      {steps.length > 0 && (
        <div className="schedule">
          <p className="hint">登録する対応事項（期限）</p>
          <ol>
            {steps.map(([label, w, d]) => (
              <li key={label} className={d < today ? "past" : ""}>{d}（{w}週間前）　{label}{d < today && "　※期限を過ぎています"}</li>
            ))}
          </ol>
        </div>
      )}
      <button type="submit" disabled={busy || !form.meeting_date}>
        {busy ? (isGeneral ? "予算案と議案書を作成中…（数分かかることがあります）" : "議案書の案を作成中…")
          : (isGeneral ? "予算案と議案書の案を作る" : "議案書の案を作る")}
      </button>
      <ErrorText error={error} />
      {docs.length > 0 && (
        <ul className="list compact">
          {docs.map((a) => (
            <li key={a.id} onClick={() => run(async () => setOpened(await api.getAiDocument(a.id)))}>
              <span className="date">{a.meeting_date}</span><span className="title">{a.title}</span>
              {a.kind === "budget" && <span className="tag">Excel</span>}
            </li>
          ))}
        </ul>
      )}
    </form>
    {opened && <AiDocModal doc={opened} onClose={() => setOpened(null)} onDelete={remove} busy={busy} />}
    </>
  );
}

// 組合ごとの設定
function SettingsCard({ settings, onSaved }) {
  const [form, setForm] = useState(settings);
  const [saved, setSaved] = useState(false);
  const { busy, error, run } = useAsync();
  useEffect(() => setForm(settings), [settings]);
  if (!form) return null;
  const set = (key) => (e) => {
    setSaved(false);
    setForm({ ...form, [key]: Number(e.target.value) });
  };
  const save = () => run(async () => {
    onSaved(await api.saveSettings(form));
    setSaved(true);
  });
  const customs = form.custom_meetings ?? [];
  const setCustom = (list) => {
    setSaved(false);
    setForm({ ...form, custom_meetings: list });
  };
  const weeks = [
    ["gm_prepare_weeks", "総会：予算案・議案書を作る"],
    ["gm_approve_weeks", "総会：理事会で承認"],
    ["gm_audit_weeks", "総会：監事の監査"],
    ["gm_distribute_weeks", "総会：招集通知・議案書の配布"],
    ["board_distribute_weeks", "理事会・その他の会議：議案書の配布"],
  ];
  return (
    <details className="card settings">
      <summary><h2>組合の設定（会議の種類・会計年度・準備の段取り）</h2></summary>
      <p className="hint">会議の種類（理事会・総会は最初から入っています）。ほかの会議を {MAX_CUSTOM_MEETINGS} つまで登録できます。議事録の分類や、議案書の会議名の選択肢になります。</p>
      <ul className="custom-meetings">
        <li><span>理事会</span></li>
        <li><span>総会（定期総会・臨時総会を含む）</span></li>
        {customs.map((name, i) => (
          <li key={i}>
            <input value={name} maxLength={20} placeholder="例：修繕委員会" aria-label={`会議名 ${i + 1}`}
              onChange={(e) => setCustom(customs.map((n, j) => (j === i ? e.target.value : n)))} />
            <button className="small danger" onClick={() => setCustom(customs.filter((_, j) => j !== i))} aria-label="外す">×</button>
          </li>
        ))}
      </ul>
      {customs.length < MAX_CUSTOM_MEETINGS && (
        <button className="small secondary" onClick={() => setCustom([...customs, ""])}>＋ 会議を追加（あと {MAX_CUSTOM_MEETINGS - customs.length} つ）</button>
      )}
      <label>会計年度の始まり
        <select value={form.fiscal_start_month} onChange={set("fiscal_start_month")}>
          {Array.from({ length: 12 }, (_, i) => i + 1).map((m) => (
            <option key={m} value={m}>{m}月〜翌{m - 1 || 12}月{m === 1 ? "（1月〜12月）" : ""}</option>
          ))}
        </select>
      </label>
      <p className="hint">準備の段取り（開催日の何週間前か）</p>
      {weeks.map(([key, label]) => (
        <label key={key} className="inline-label">{label}
          <span><input type="number" min="1" max="26" value={form[key]} onChange={set(key)} /> 週間前</span>
        </label>
      ))}
      <button onClick={save} disabled={busy}>{busy ? "保存中…" : "保存する"}</button>
      {saved && <p className="hint">保存しました。</p>}
      <ErrorText error={error} />
    </details>
  );
}

// 理事会で決議した作業の進み具合を、担当者ごとにまとめて確認する
function ProgressCheck({ tasks, mailReady, onChanged }) {
  const [preview, setPreview] = useState(null);
  const { busy, error, run } = useAsync();
  const open = tasks.filter((t) => t.status === "open");
  const people = Object.entries(open.reduce((acc, t) => {
    (acc[t.assignee] ??= []).push(t);
    return acc;
  }, {}));
  const check = (name, items) => {
    const email = items.find((t) => t.email)?.email;
    if (mailReady && email && !confirm(`${name}（${email}）に、未完了の作業 ${items.length} 件の進み具合をメールで尋ねますか？`)) return;
    run(async () => {
      setPreview({ ...(await api.checkProgress(name)), name, items });
      onChanged();
    });
  };
  const markChecked = () => run(async () => {
    for (const t of preview.items) await api.updateTask(t.id, { checked: true });
    setPreview(null);
    onChanged();
  });
  if (people.length === 0) {
    return tasks.length === 0
      ? <p className="hint">対応事項はまだありません。「議事録づくり」で議事録案を作ると、ここで進み具合を尋ねられます。</p>
      : <p className="all-done">すべての対応事項が完了しています。進み具合を尋ねる相手はいません。</p>;
  }
  return (
    <div className="card">
      <h2>担当者に進捗を確認</h2>
      <p className="hint">理事会で決議した作業のうち未完了のものを、担当者ごとに1通にまとめて尋ねます。返事は各対応事項の「進捗」に書き留めてください。</p>
      <ul className="people">
        {people.map(([name, items]) => {
          const last = items.map((t) => t.checked_at).filter(Boolean).sort().pop();
          const overdue = items.filter((t) => t.due_date && t.due_date < new Date().toISOString().slice(0, 10)).length;
          return (
            <li key={name}>
              <div className="task-body">
                <strong>{name}</strong>　未完了 {items.length} 件{overdue > 0 && <span className="overdue">（期限切れ {overdue} 件）</span>}
                <div className="meta">{last ? `前回の確認：${last.slice(0, 10)}` : "まだ確認していません"}</div>
              </div>
              <button className="small" onClick={() => check(name, items)} disabled={busy}>確認する</button>
            </li>
          );
        })}
      </ul>
      <ErrorText error={error} />
      {preview && (
        <MailPreview preview={preview} onClose={() => setPreview(null)}
          extra={!preview.sent && <button className="secondary" onClick={markChecked} disabled={busy}>別の方法で確認した</button>} />
      )}
    </div>
  );
}

// 理事長の引継ぎ：日ごろ書き溜める引継ぎ事項と、交代時に AI がまとめる引継ぎ書
function Handover() {
  const [notes, setNotes] = useState([]);
  const [handovers, setHandovers] = useState([]);
  const [content, setContent] = useState("");
  const [author, setAuthor] = useState("");
  const [names, setNames] = useState({ from_name: "", to_name: "" });
  const [opened, setOpened] = useState(null);
  const { busy, error, run } = useAsync();
  const load = async () => {
    setNotes(await api.listNotes());
    setHandovers(await api.listHandovers());
  };
  useEffect(() => {
    run(load);
  }, []);
  const add = (e) => {
    e.preventDefault();
    run(async () => {
      setNotes(await api.addNote(content, author));
      setContent("");
    });
  };
  const removeNote = (n) => {
    if (!confirm("この引継ぎ事項を削除しますか？")) return;
    run(async () => {
      await api.deleteNote(n.id);
      await load();
    });
  };
  const create = () => run(async () => {
    setOpened(await api.createHandover(names));
    await load();
  });
  const removeDoc = (doc) => {
    if (!confirm("この引継ぎ書を削除しますか？")) return;
    run(async () => {
      await api.deleteDocument(doc.id);
      setOpened(null);
      await load();
    });
  };
  return (
    <div className="card">
      <h2>理事長の引継ぎ</h2>
      <p className="hint">次の理事長に伝えたいことを、気づいたときに書き留めてください。役員の交代時に「引継ぎ書を作る」を押すと、書き留めた事項と議事録・対応事項・見積書・財政資料をもとに AI が引継ぎ書をまとめます。</p>
      <form onSubmit={add}>
        <label>引継ぎ事項
          <textarea rows={2} value={content} onChange={(e) => setContent(e.target.value)} placeholder="例：管理会社との契約更新は毎年3月。更新前に見積の見直しを依頼すること" />
        </label>
        <div className="row">
          <label>書いた人（任意）<input value={author} onChange={(e) => setAuthor(e.target.value)} /></label>
        </div>
        <button type="submit" className="secondary" disabled={busy || !content.trim()}>書き留める</button>
      </form>
      {notes.length > 0 && (
        <ul className="notes">
          {notes.map((n) => (
            <li key={n.id}>
              <div className="task-body">{n.content}<div className="meta">{n.created_at.slice(0, 10)}{n.author && `／${n.author}`}</div></div>
              <button className="small danger" onClick={() => removeNote(n)} disabled={busy} aria-label="削除">×</button>
            </li>
          ))}
        </ul>
      )}
      <h4>引継ぎ書を作る</h4>
      <div className="row">
        <label>前任の理事長<input value={names.from_name} onChange={(e) => setNames({ ...names, from_name: e.target.value })} /></label>
        <label>後任の理事長<input value={names.to_name} onChange={(e) => setNames({ ...names, to_name: e.target.value })} /></label>
      </div>
      <button onClick={create} disabled={busy}>{busy ? "作成中…" : "引継ぎ書を作る"}</button>
      <ErrorText error={error} />
      {handovers.length > 0 && (
        <ul className="list compact">
          {handovers.map((h) => (
            <li key={h.id} onClick={() => run(async () => setOpened(await api.getAiDocument(h.id)))}>
              <span className="title">{h.title}</span>
            </li>
          ))}
        </ul>
      )}
      {opened && <AiDocModal doc={opened} onClose={() => setOpened(null)} onDelete={removeDoc} busy={busy} />}
    </div>
  );
}
