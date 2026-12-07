/**
 * The workbench's map: ten places on the left rail, each with the pages it
 * holds. Flat feature URLs stay canonical, so every link in the app keeps
 * working; this only decides which rail item lights up and which section tabs
 * show under the header.
 */
import {
  Bot,
  CalendarDays,
  FileText,
  FolderKanban,
  FolderOpen,
  Mail,
  MessagesSquare,
  ShieldCheck,
  Sun,
  Wallet,
  type LucideIcon,
} from "lucide-react";
import { BRAND, hasFeature, hasOptInFeature } from "@/lib/brand";

/** PMI's rail says "Odoo"; a brand whose ERP is something else (or none yet) says "ERP". */
const ERP_LABEL = BRAND.erpDefault === "odoo" ? "Odoo" : "ERP";

export interface RailPage {
  route: string;
  label: string;
  /** Show a count from the badge store. */
  badge?: "waiting" | "assistant" | "team";
}

export interface RailItem {
  id: string;
  label: string;
  icon: LucideIcon;
  route: string;
  /** Pages under this item. One page means no section tabs are drawn. */
  pages: RailPage[];
  /** Route prefixes that also belong here (detail pages, hub twins). */
  also?: string[];
}

const ALL_RAIL: RailItem[] = [
  {
    id: "today",
    label: "Today",
    icon: Sun,
    route: "/today",
    pages: [
      { route: "/today", label: "Today" },
      { route: "/waiting", label: "Waiting for you", badge: "waiting" },
      { route: "/assistant", label: "Suggestions", badge: "assistant" },
      { route: "/notes", label: "Notes" },
    ],
    also: ["/dashboard", "/approvals", "/notifications"],
  },
  {
    id: "gerry",
    label: "Gerry",
    icon: Bot,
    route: "/chat",
    pages: [{ route: "/chat", label: "Conversations" }],
    also: ["/hub/chat", "/gerry"],
  },
  {
    id: "projects",
    label: "Projects",
    icon: FolderOpen,
    route: "/projects",
    pages: [{ route: "/projects", label: "Projects" }],
    also: ["/hub/projects", "/workrooms"],
  },
  {
    id: "tasks",
    label: "Tasks",
    icon: FolderKanban,
    route: "/tasks",
    pages: [{ route: "/tasks", label: "Tasks" }],
    also: ["/scheduled-tasks"],
  },
  {
    id: "team",
    label: "Team",
    icon: MessagesSquare,
    route: "/team",
    pages: [{ route: "/team", label: "Team", badge: "team" }],
  },
  {
    id: "mail",
    label: "Mail",
    icon: Mail,
    route: "/inbox",
    pages: [
      { route: "/inbox", label: "Inbox" },
      { route: "/contacts", label: "Contacts" },
      { route: "/pipeline", label: "Pipeline" },
    ],
    also: ["/emails"],
  },
  {
    id: "knowledge",
    label: "Knowledge",
    icon: FileText,
    route: "/documents",
    pages: [
      { route: "/documents", label: "Knowledge Base" },
      { route: "/browser", label: "Browser" },
      { route: "/research", label: "Research" },
      { route: "/skills", label: "Skills" },
    ],
    also: ["/search", "/files"],
  },
  {
    id: "calendar",
    label: "Calendar",
    icon: CalendarDays,
    route: "/calendar",
    pages: [
      { route: "/calendar", label: "Calendar" },
      { route: "/meetings", label: "Meetings" },
    ],
  },
  {
    id: "compliance",
    label: "Compliance",
    icon: ShieldCheck,
    route: "/regulatory",
    pages: [
      { route: "/regulatory", label: "Regulatory" },
      { route: "/audit", label: "Audit trail" },
    ],
  },
  {
    id: "finance",
    label: "Finance",
    icon: Wallet,
    route: "/budgets",
    pages: [
      { route: "/budgets", label: "Budgets" },
      { route: "/bank", label: "Bank" },
      { route: "/quickbooks", label: "QuickBooks" },
      { route: "/odoo", label: ERP_LABEL },
    ],
  },
];

export const RAIL: RailItem[] = ALL_RAIL.map(applyFeatures).filter(
  (item): item is RailItem => item !== null,
);

/** Drop the pages a brand has switched off; an item with no pages left goes too. */
function applyFeatures(item: RailItem): RailItem | null {
  const gate: Record<string, Parameters<typeof hasFeature>[0]> = {
    "/regulatory": "regulatory",
    "/odoo": "erp",
    "/budgets": "budgets",
    "/meetings": "meetings",
    "/team": "hub",
  };
  // Pages a brand has to switch on (absent from brand.json means off).
  const optIn: Record<string, Parameters<typeof hasOptInFeature>[0]> = { "/pipeline": "pipeline", "/bank": "finance", "/quickbooks": "finance", "/skills": "skills" };
  const pages = item.pages.filter(
    (p) => (!gate[p.route] || hasFeature(gate[p.route])) && (!optIn[p.route] || hasOptInFeature(optIn[p.route])),
  );
  if (!pages.length) return null;
  if (pages.length === item.pages.length) return item;
  const label = item.id === "compliance" && !hasFeature("regulatory") ? "Audit" : item.label;
  return { ...item, label, pages, route: pages[0].route };
}

/** Where a planet of the old shell lands in this one. */
export const PLANET_TO_RAIL: Record<string, string> = {
  work: "/projects",
  knowledge: "/documents",
  communications: "/inbox",
  odoo: "/budgets",
  compliance: "/regulatory",
  administration: "/settings",
};

function under(pathname: string, route: string): boolean {
  return pathname === route || pathname.startsWith(route + "/") || pathname.startsWith(route + "?");
}

/** The rail item a path belongs to, if any. */
export function railItemFor(pathname: string): RailItem | null {
  for (const item of RAIL) {
    if (item.pages.some((p) => under(pathname, p.route))) return item;
    if (item.also?.some((a) => under(pathname, a))) return item;
  }
  return null;
}

/** The page within its rail item, for the section tab strip. */
export function railPageFor(pathname: string): RailPage | null {
  const item = railItemFor(pathname);
  return item?.pages.find((p) => under(pathname, p.route)) ?? null;
}
