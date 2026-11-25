// E2: typed client for versioned evaluation datasets (/api/v3/datasets). The backend validates, hashes, versions and
// authorizes; this module only calls it.

import { api } from "@/lib/api";

export interface DatasetVersion {
  id: string; dataset_id: string; version: number; content_hash: string; schema_version: string; case_count: number;
  size_bytes: number; case_ids: string[]; note: string | null; created_by: string; created_at: string;
  cases?: Record<string, unknown>[]; created?: boolean;
}

export interface Dataset {
  id: string; name: string; description: string | null; agent_id: string; source: string; created_by: string;
  created_at: string; version_count: number; latest_version: DatasetVersion | null;
}

export const datasetsApi = {
  list: () => api.get<{ items: Dataset[] }>("/v3/datasets"),
  get: (id: string) => api.get<Dataset>(`/v3/datasets/${encodeURIComponent(id)}`),
  create: (d: { name: string; agent_id: string; source: string; description?: string }) =>
    api.post<Dataset>("/v3/datasets", d),
  versions: (id: string) => api.get<{ items: DatasetVersion[] }>(`/v3/datasets/${encodeURIComponent(id)}/versions`),
  version: (id: string, v: number) =>
    api.get<DatasetVersion>(`/v3/datasets/${encodeURIComponent(id)}/versions/${v}?include_cases=true`),
  upload: (id: string, jsonl: string, note?: string) =>
    api.post<DatasetVersion>(`/v3/datasets/${encodeURIComponent(id)}/versions`, { jsonl, note: note || undefined }),
};

export function shortHash(h: string): string {
  return h.slice(0, 12);
}
