"use client";

import { X } from "lucide-react";
import { useEffect, useRef, useState, type FormEvent } from "react";

import { apiGet, apiPatch, apiPost } from "@/lib/api";
import type { Repository } from "@/lib/types";

type SyncSummary = {
  status: string;
  message: string;
  errors?: string[];
};

type ProjectSettings = Repository & {
  has_access_token: boolean;
  sync_metadata?: SyncSummary | null;
};

const fieldClass = "mt-1 w-full rounded-md border border-line bg-white px-3 py-2 text-sm text-ink";

export function ProjectSettingsDialog({ repo, onClose, onSynced }: {
  repo: Repository;
  onClose: () => void;
  onSynced: () => Promise<void>;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [saved, setSaved] = useState<ProjectSettings | null>(null);
  const [localPath, setLocalPath] = useState("");
  const [token, setToken] = useState("");
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const endpoint = `/api/repos/${repo.id}`;

  useEffect(() => {
    const element = dialog.current;
    element?.showModal();
    return () => element?.close();
  }, []);

  useEffect(() => {
    let active = true;
    apiGet<ProjectSettings>(endpoint + "/settings")
      .then(data => {
        if (!active) return;
        setSaved(data);
        setLocalPath(data.local_path ?? "");
      })
      .catch(error => { if (active) setError(error.message); });
    return () => { active = false; };
  }, [endpoint]);

  async function saveAndSync(event: FormEvent) {
    event.preventDefault();
    if (!saved || busy) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const path = localPath.trim();
      const changes: { local_path?: string | null; token?: string } = {};
      if (path !== (saved.local_path ?? "")) changes.local_path = path || null;
      if (token.trim()) changes.token = token.trim();
      if (Object.keys(changes).length) {
        const updated = await apiPatch<ProjectSettings>(endpoint + "/settings", changes);
        setSaved(updated);
        setLocalPath(updated.local_path ?? "");
        setToken("");
      }
    } catch (error) {
      setError(error instanceof Error ? error.message : "项目配置保存失败。");
      setBusy(false);
      return;
    }

    let syncError = "";
    try {
      const result = await apiPost<SyncSummary>(endpoint + "/sync", { limit: 50 });
      setNotice(result.message);
      if (result.errors?.length) setError(result.errors.join(" · "));
    } catch (error) {
      syncError = error instanceof Error ? error.message : "同步失败。";
      setError("配置已保存，业务数据同步失败。" + syncError);
    }

    const [settingsResult] = await Promise.allSettled([
      apiGet<ProjectSettings>(endpoint + "/settings"),
      onSynced(),
    ]);
    if (settingsResult.status === "fulfilled") {
      setSaved(settingsResult.value);
      const details = settingsResult.value.sync_metadata?.errors;
      if (syncError && details?.length) {
        setError("配置已保存，业务数据同步失败。" + details.join(" · "));
      }
    }
    setBusy(false);
  }

  return (
    <dialog
      ref={dialog}
      aria-labelledby="project-settings-title"
      onCancel={event => { event.preventDefault(); if (!busy) onClose(); }}
      className="m-auto max-h-[calc(100dvh-2rem)] w-[calc(100%-2rem)] max-w-lg overflow-y-auto rounded-lg border border-line bg-white text-ink shadow-xl backdrop:bg-slate-950/35"
    >
      <div className="flex items-start justify-between gap-4 border-b border-line bg-[#eef9fb] px-5 py-4">
        <div className="min-w-0">
          <h2 id="project-settings-title" className="text-lg font-semibold">管理项目</h2>
          <p className="mt-1 break-all text-sm text-slate-600">{repo.full_name}</p>
        </div>
        <button type="button" onClick={onClose} disabled={busy} aria-label="关闭"
          className="shrink-0 rounded-md p-2 text-slate-600 hover:bg-white disabled:opacity-60">
          <X className="h-4 w-4" />
        </button>
      </div>

      <form onSubmit={saveAndSync} className="space-y-4 p-5">
        {saved ? (
          <fieldset disabled={busy} className="min-w-0 space-y-4">
            <label className="block text-sm font-medium">
              仓库地址
              <input className={fieldClass + " bg-slate-50 text-slate-600"} readOnly
                value={saved.clone_url ?? (saved.provider === "github" ? `https://github.com/${saved.full_name}` : "")} />
            </label>
            <label className="block text-sm font-medium">
              本地仓库路径
              <input className={fieldClass} value={localPath}
                onChange={event => setLocalPath(event.target.value)} placeholder="默认缓存目录" />
              <span className="mt-1 block text-xs font-normal text-slate-500">
                填写后端可访问的本地 Git 工作树路径，留空时使用默认缓存。
              </span>
            </label>
            <label className="block text-sm font-medium">
              Access Token
              <input className={fieldClass} type="password" autoComplete="new-password" value={token}
                onChange={event => setToken(event.target.value)}
                placeholder={saved.has_access_token ? "已配置，留空保留原 Token" : "私有仓库需要有读取权限的 Token"} />
            </label>
            <div className="rounded-md bg-panel p-3 text-sm text-slate-600">
              <p>{saved.sync_metadata?.message ?? (saved.last_sync_at ? "缺少同步详情。" : "项目还没有同步过。")}</p>
              {saved.last_sync_at && <p className="mt-1 text-xs">最近成功同步 {new Date(saved.last_sync_at).toLocaleString()}</p>}
            </div>
          </fieldset>
        ) : !error && <p role="status" className="text-sm text-slate-600">正在读取项目配置…</p>}
        {notice && <p role="status" className="text-sm text-accent">{notice}</p>}
        {error && <p role="alert" className="break-words text-sm text-rose-700">{error}</p>}
        <button type="submit" disabled={!saved || busy}
          className="rounded-md bg-accent px-4 py-2 text-sm font-medium text-white disabled:opacity-60">
          {busy ? "保存并同步中…" : "保存并同步"}
        </button>
      </form>
    </dialog>
  );
}
