"use client";

import { Bot, CheckCircle2, KeyRound, Save, Scale } from "lucide-react";
import { useEffect, useState, type FormEvent } from "react";

import { Card, PageTitle, PrimaryButton } from "@/components/ui/card";
import { apiDelete, apiGet, apiPost } from "@/lib/api";

const endpoint = "/api/settings/models";
const inputClass = "mt-2 w-full rounded-md border border-line bg-white px-3 py-2.5 text-sm text-ink outline-none focus:border-accent focus:ring-2 focus:ring-teal-100";

type SavedModel = { base_url: string; model: string; has_key: boolean };
type Settings = { revision: string; chat: SavedModel; judge: SavedModel | null };
type Draft = { base_url: string; model: string; api_key: string };

function draft(model: SavedModel): Draft {
  return { base_url: model.base_url, model: model.model, api_key: "" };
}

function ModelFields({ label, value, saved, onChange }: {
  label: string;
  value: Draft;
  saved: SavedModel | null;
  onChange: (value: Draft) => void;
}) {
  const sameUrl = value.base_url.trim().replace(/\/+$/, "") === saved?.base_url.replace(/\/+$/, "");
  const keepKey = saved?.has_key && sameUrl;
  return (
    <div className="mt-5 grid gap-4 text-sm font-medium text-slate-700 sm:grid-cols-2">
      <label>
        API 基础地址
        <input className={inputClass} type="url" required aria-label={label + " API 基础地址"}
          placeholder="https://api.example.com/v1" spellCheck={false} value={value.base_url}
          onChange={event => onChange({ ...value, base_url: event.target.value })} />
      </label>
      <label>
        模型名称
        <input className={inputClass} required maxLength={200} aria-label={label + "名称"}
          placeholder="填写服务商提供的模型 ID" spellCheck={false} value={value.model}
          onChange={event => onChange({ ...value, model: event.target.value })} />
      </label>
      <label className="sm:col-span-2">
        API Key
        <div className="relative">
          <KeyRound className="absolute left-3 top-[21px] h-4 w-4 text-slate-400" />
          <input className={inputClass + " pl-10"} type="password" autoComplete="new-password"
            aria-label={label + " API Key"} required={!keepKey} value={value.api_key}
            placeholder={keepKey ? "已配置，留空保留原密钥" : saved?.has_key ? "服务地址已更换，请重新填写密钥" : "输入 API Key"}
            onChange={event => onChange({ ...value, api_key: event.target.value })} />
        </div>
      </label>
    </div>
  );
}

export default function ModelSettingsPage() {
  const [saved, setSaved] = useState<Settings | null>(null);
  const [chat, setChat] = useState<Draft | null>(null);
  const [judge, setJudge] = useState<Draft | null>(null);
  const [shared, setShared] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  function populate(data: Settings) {
    setSaved(data);
    setChat(draft(data.chat));
    setJudge(draft(data.judge ?? data.chat));
    setShared(!data.judge);
  }

  useEffect(() => {
    let active = true;
    apiGet<Settings>(endpoint)
      .then(data => { if (active) populate(data); })
      .catch(err => { if (active) setError(err.message || "读取模型设置失败"); });
    return () => { active = false; };
  }, []);

  async function update(reset: boolean) {
    if (!saved || busy) return;
    if (reset && !window.confirm("清除页面保存的模型和密钥，恢复后端启动时的配置？")) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const data = reset
        ? await apiDelete<Settings>(endpoint + "?revision=" + encodeURIComponent(saved.revision))
        : await apiPost<Settings>(endpoint, { revision: saved.revision, chat, judge: shared ? null : judge });
      populate(data);
      setNotice(reset ? "已恢复后端默认配置。" : "设置已保存，下一次对话和评测将使用新配置。");
    } catch (err) {
      setError(err instanceof Error ? err.message : "保存失败，请重试。");
    } finally {
      setBusy(false);
    }
  }

  function submit(event: FormEvent) {
    event.preventDefault();
    void update(false);
  }

  return (
    <div className="mx-auto max-w-3xl py-5 sm:px-3">
      <PageTitle title="模型设置" description="配置兼容 OpenAI Chat Completions 的模型服务。所有项目共用这套设置，密钥由本机后端加密保存。" />
      {saved && chat && judge ? (
        <form onSubmit={submit} onChange={() => { setNotice(""); setError(""); }}>
          <fieldset disabled={busy} className="min-w-0 space-y-4">
            <Card>
              <div className="flex items-center gap-2">
                <Bot className="h-5 w-5 text-accent" />
                <h2 className="font-semibold">对话模型</h2>
                <span className={`ml-auto text-xs ${saved.chat.has_key ? "text-accent" : "text-amber-700"}`}>
                  {saved.chat.has_key ? "已配置密钥" : "待配置密钥"}
                </span>
              </div>
              <p className="mt-2 text-sm text-slate-500">用于 Agent 对话、研发分析和评测答题。</p>
              <ModelFields label="对话模型" value={chat} saved={saved.chat} onChange={setChat} />
            </Card>
            <Card>
              <div className="flex flex-wrap items-center justify-between gap-3">
                <h2 className="flex items-center gap-2 font-semibold">
                  <Scale className="h-5 w-5 text-accent" />RAGAS 评分模型
                </h2>
                <label className="flex cursor-pointer items-center gap-2 text-sm text-slate-700">
                  <input type="checkbox" className="h-4 w-4 accent-teal-700" checked={shared}
                    onChange={event => setShared(event.target.checked)} />
                  复用对话模型
                </label>
              </div>
              <p className="mt-2 text-sm text-slate-500">
                {shared ? "评分时使用上方的模型、服务地址和密钥。" : "单独指定用于评估回答质量的模型。"}
              </p>
              {!shared && <ModelFields label="评分模型" value={judge} saved={saved.judge} onChange={setJudge} />}
            </Card>
            <div className="flex flex-wrap items-center justify-between gap-3">
              <button type="button" className="text-sm text-slate-600 hover:text-accent disabled:text-slate-400"
                disabled={saved.revision === "default"} onClick={() => update(true)}>恢复后端默认配置</button>
              <PrimaryButton type="submit" className="gap-2"><Save className="h-4 w-4" />{busy ? "正在保存…" : "保存设置"}</PrimaryButton>
            </div>
          </fieldset>
        </form>
      ) : !error && <p role="status">正在读取模型设置…</p>}
      {error && <p role="alert" className="mt-4 rounded-md bg-rose-50 p-3 text-sm text-rose-800">{error}</p>}
      {notice && <p role="status" className="mt-4 flex items-center gap-2 rounded-md bg-teal-50 p-3 text-sm text-teal-800">
        <CheckCircle2 className="h-4 w-4" />{notice}
      </p>}
    </div>
  );
}
