// ── User Management ────────────────────────────────────────────────────────────

export interface User {
  id: string;
  email: string;
  display_name: string;
  role: string;
  is_active: boolean;
  can_write_regulatory: boolean;
  /** May sign the review checklist that lets a regulatory skill into use. */
  quality_reviewer?: boolean;
  created_at: string;
}

export interface CreateUserRequest {
  email: string;
  display_name: string;
  password: string;
  role: string;
  can_write_regulatory?: boolean;
}

export interface UpdateUserRequest {
  display_name?: string;
  is_active?: boolean;
  role?: string;
  can_write_regulatory?: boolean;
  quality_reviewer?: boolean;
}

export interface InviteRequest {
  email: string;
  display_name?: string;
  message?: string;
}

export interface InviteResult {
  sent: boolean;
  email: string;
  message: string;
}
