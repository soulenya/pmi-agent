/**
 * What Gerry says out loud the moment a lookup starts, so a voice turn is not
 * silent while the tool runs. Short, said once per turn.
 */
import { speakText } from "@/api/voice";

const LINES: Record<string, string> = {
  get_calendar_events: "Checking your calendar.",
  search_gmail: "Checking your email.",
  read_gmail_message: "Reading that email.",
  search_contacts: "Looking that up in your contacts.",
  search_knowledge_base: "Searching the knowledge base.",
  read_knowledge_base_document: "Reading the document.",
  search_meetings: "Checking your meeting notes.",
  list_meetings: "Checking your meetings.",
  search_drive: "Looking in Drive.",
  search_drive_content: "Looking in Drive.",
  read_drive_file: "Reading the file.",
  get_tasks: "Checking your tasks.",
  search_web: "Searching the web.",
};

// Bookkeeping the user never asked for; saying it would only be noise.
const SILENT = new Set(["working_memory", "more_tools"]);

/** The line to speak for a tool that has just started, or null to stay quiet. */
export function lookupLine(toolName: string, label?: string): string | null {
  if (SILENT.has(toolName)) return null;
  if (LINES[toolName]) return LINES[toolName];
  // The on-screen label, without the query or title it may carry.
  const text = (label ?? "").split(/ for "|: |…|\.\.\./)[0].trim();
  if (!text || text.startsWith("Running ")) return "One moment.";
  return `${text}.`;
}

// The same few lines are said again and again; after the first time each is instant.
const clips = new Map<string, Promise<Blob>>();

export function speakLookupLine(text: string): Promise<Blob> {
  let clip = clips.get(text);
  if (!clip) {
    clip = speakText(text);
    clips.set(text, clip);
    clip.catch(() => clips.delete(text));
  }
  return clip;
}
