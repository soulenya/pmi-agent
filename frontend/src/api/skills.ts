/**
 * Learned skills: the procedures Gerry has written down for jobs that come up
 * again. One store for the whole company, kept on the hub: a desktop reaches
 * it through the hub proxy, a browser on the hub directly, and both use the
 * same path. A brand with no hub keeps the store on the install itself.
 */
import { apiClient } from "@/api/client";
import { hasFeature } from "@/lib/brand";

/** True when the store is on the hub rather than on this install. */
export const SKILLS_ON_HUB = hasFeature("hub");

const S = SKILLS_ON_HUB ? "/hub/api/skills" : "/skills";

export type SkillScope = "routine" | "consequential" | "regulatory";
export type SkillStatus = "draft" | "approved" | "retired";
export type SkillVersionState = "pending" | "active" | "superseded" | "rejected";

export interface SkillChecklistItem {
  key: string;
  label: string;
}

export interface SkillsMeta {
  /** The signed-in person is the administrator: may edit, roll back and retire. */
  can_manage: boolean;
  quality_reviewer: boolean;
  scopes: string[];
  /** The review checklist a regulatory skill is signed against. */
  checklist: SkillChecklistItem[];
}

export interface Skill {
  id: string;
  slug: string;
  title: string;
  /** When to use it. */
  description: string;
  scope: SkillScope;
  status: SkillStatus;
  active_version_id: string | null;
  origin_agent: string | null;
  origin_conversation_id: string | null;
  use_count: number;
  last_used_at: string | null;
  retired_at: string | null;
  /** Why it was retired: the administrator's reason, or that nobody used it. */
  retire_note: string;
  /** When an approved skill will be retired if nobody follows it before then. */
  retires_on: string | null;
  created_at: string | null;
  updated_at: string | null;
  has_pending_version: boolean;
}

export interface SkillReview {
  reviewer: string;
  decision: string;
  checklist: Record<string, boolean> | null;
  note: string | null;
  signed_at: string | null;
}

export interface SkillVersion {
  id: string;
  version_no: number;
  title: string;
  description: string;
  body: string;
  allowed_tools: string[];
  brain_refs: string[];
  scope: SkillScope;
  state: SkillVersionState;
  change_reason: string | null;
  author_kind: "agent" | "user";
  /** Display name of the person who wrote it, or the person Gerry wrote it for. */
  author: string;
  origin_agent: string | null;
  origin_conversation_id: string | null;
  evidence: string | null;
  content_hash: string | null;
  decided_by_name: string;
  decided_at: string | null;
  decision_note: string | null;
  created_at: string | null;
  reviews: SkillReview[];
}

/** A skill with every version of it, newest first. */
export type SkillDetail = Skill & { versions: SkillVersion[] };

export interface SkillEdit {
  title: string;
  description: string;
  body: string;
  tools: string[];
  brain_refs: string[];
  reason: string;
}

export async function getSkillsMeta(): Promise<SkillsMeta> {
  return (await apiClient.get<SkillsMeta>(`${S}/meta`)).data;
}

export async function listSkills(params: { status?: SkillStatus; q?: string }): Promise<Skill[]> {
  return (await apiClient.get<Skill[]>(S, { params })).data;
}

export async function getSkill(id: string): Promise<SkillDetail> {
  return (await apiClient.get<SkillDetail>(`${S}/${id}`)).data;
}

/** Saves a new version; the one before it stays in the history. */
export async function editSkill(id: string, body: SkillEdit): Promise<SkillDetail> {
  return (await apiClient.put<SkillDetail>(`${S}/${id}`, body)).data;
}

export async function rollbackSkill(id: string, versionNo: number, reason: string): Promise<SkillDetail> {
  return (await apiClient.post<SkillDetail>(`${S}/${id}/rollback`, { version_no: versionNo, reason })).data;
}

export async function retireSkill(id: string, reason: string): Promise<SkillDetail> {
  return (await apiClient.post<SkillDetail>(`${S}/${id}/retire`, { reason })).data;
}
