/**
 * Voice as a mode of any conversation: listen, send, speak the reply, listen
 * again. The host owns the socket; it calls onToken / onDone / onError with
 * what arrives and sends `voice: voiceMode` with what the user says.
 */
import { useCallback, useEffect, useRef, useState } from "react";

import { speakText, warmVoice } from "@/api/voice";
import { useVoiceConversation } from "@/hooks/useVoiceConversation";
import { lookupLine, speakLookupLine } from "@/lib/lookupLines";
import { SentenceSpeaker } from "@/lib/sentenceSpeaker";

/** "ready" is push-to-talk waiting for the key; hands-free never rests there. */
export type VoicePhase = "ready" | "listening" | "transcribing" | "thinking" | "speaking";

export interface UseVoiceModeOptions {
  /** What the user said, ready to send. */
  onTranscript: (text: string) => void;
  /** Read replies aloud even outside voice mode (Settings > Voice). */
  speakReplies?: boolean;
  /** Hold Space (or the banner's button) to talk, instead of pausing to send (Settings > Voice). */
  pushToTalk?: boolean;
}

function isTyping(target: EventTarget | null): boolean {
  const el = target as HTMLElement | null;
  return !!el && (el.tagName === "INPUT" || el.tagName === "TEXTAREA" || el.tagName === "SELECT" || el.isContentEditable);
}

export function useVoiceMode({ onTranscript, speakReplies = false, pushToTalk = false }: UseVoiceModeOptions) {
  const [voiceMode, setVoiceMode] = useState(false);
  const voiceModeRef = useRef(false);
  useEffect(() => {
    voiceModeRef.current = voiceMode;
  }, [voiceMode]);
  const speakRepliesRef = useRef(speakReplies);
  useEffect(() => {
    speakRepliesRef.current = speakReplies;
  }, [speakReplies]);
  const pushToTalkRef = useRef(pushToTalk);
  useEffect(() => {
    pushToTalkRef.current = pushToTalk;
  }, [pushToTalk]);

  const [speaking, setSpeaking] = useState(false);
  // Between sending what was said and the end of the reply.
  const [awaiting, setAwaiting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const speakerRef = useRef<SentenceSpeaker | null>(null);
  const audioRef = useRef<HTMLAudioElement | null>(null);
  // One spoken "checking…" line per turn, and none once the answer has begun.
  const lookupSaidRef = useRef(false);
  const onTranscriptRef = useRef(onTranscript);
  useEffect(() => {
    onTranscriptRef.current = onTranscript;
  }, [onTranscript]);

  const { status, start, stop, finish } = useVoiceConversation({
    onTranscript: (text) => {
      setError(null);
      lookupSaidRef.current = false;
      setAwaiting(true);
      onTranscriptRef.current(text);
    },
    onError: (message) => {
      setError(message);
      if (message.startsWith("Microphone")) setVoiceMode(false);
    },
  });

  /** Hands-free listens again by itself; push-to-talk waits for the key. */
  const listen = useCallback(() => {
    if (!pushToTalkRef.current) void start();
  }, [start]);

  const stopAudio = useCallback(() => {
    speakerRef.current?.cancel();
    speakerRef.current = null;
    audioRef.current?.pause();
    setSpeaking(false);
  }, []);

  const exit = useCallback(() => {
    setVoiceMode(false);
    setError(null);
    setAwaiting(false);
    stop();
    stopAudio();
  }, [stop, stopAudio]);

  const toggle = useCallback(() => {
    if (voiceModeRef.current) {
      exit();
    } else {
      setError(null);
      setVoiceMode(true);
      // Reads today's calendar, tasks and mail now, so the first question need not wait for them.
      void warmVoice().catch(() => undefined);
      if (pushToTalkRef.current) {
        // Space is the talk key; a focused box or button would take it instead.
        (document.activeElement as HTMLElement | null)?.blur?.();
      } else {
        void start();
      }
    }
  }, [exit, start]);

  /** Barge in: stop Gerry and listen right away. */
  const interrupt = useCallback(() => {
    stopAudio();
    if (voiceModeRef.current) listen();
  }, [stopAudio, listen]);

  /** Push-to-talk: the key or button went down. Talking over Gerry stops Gerry. */
  const holdStart = useCallback(() => {
    if (!voiceModeRef.current || !pushToTalkRef.current) return;
    stopAudio();
    setError(null);
    void start(true);
  }, [start, stopAudio]);

  /** Push-to-talk: released — send what was said. */
  const holdEnd = useCallback(() => {
    if (pushToTalkRef.current) finish();
  }, [finish]);

  useEffect(() => {
    if (!voiceMode) return;
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && exit();
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [voiceMode, exit]);

  useEffect(() => {
    if (!voiceMode || !pushToTalk) return;
    let held = false;
    const down = (e: KeyboardEvent) => {
      if (e.code !== "Space" || isTyping(e.target)) return;
      e.preventDefault();
      if (held || e.repeat) return;
      held = true;
      holdStart();
    };
    const up = (e: KeyboardEvent) => {
      if (e.code !== "Space" || !held) return;
      e.preventDefault();
      held = false;
      holdEnd();
    };
    const lostFocus = () => {
      if (!held) return;
      held = false;
      holdEnd();
    };
    window.addEventListener("keydown", down);
    window.addEventListener("keyup", up);
    window.addEventListener("blur", lostFocus);
    return () => {
      window.removeEventListener("keydown", down);
      window.removeEventListener("keyup", up);
      window.removeEventListener("blur", lostFocus);
    };
  }, [voiceMode, pushToTalk, holdStart, holdEnd]);

  // Release the mic and the speaker when the host unmounts.
  useEffect(
    () => () => {
      stop();
      speakerRef.current?.cancel();
      audioRef.current?.pause();
    },
    [stop],
  );

  const playWhole = useCallback(
    async (text: string) => {
      if (!text.trim()) return;
      const loop = voiceModeRef.current;
      try {
        const blob = await speakText(text);
        audioRef.current?.pause();
        const url = URL.createObjectURL(blob);
        const audio = new Audio(url);
        audioRef.current = audio;
        if (loop) setSpeaking(true);
        audio.onended = () => {
          URL.revokeObjectURL(url);
          if (loop) {
            setSpeaking(false);
            if (voiceModeRef.current) listen();
          }
        };
        await audio.play();
      } catch {
        if (loop) {
          setSpeaking(false);
          if (voiceModeRef.current) listen();
        }
      }
    },
    [listen],
  );

  const ensureSpeaker = useCallback(() => {
    if (!speakerRef.current) {
      speakerRef.current = new SentenceSpeaker({
        onStart: () => {
          if (voiceModeRef.current) setSpeaking(true);
        },
        onAllDone: () => {
          speakerRef.current = null;
          if (voiceModeRef.current) {
            setSpeaking(false);
            listen();
          }
        },
      });
    }
    return speakerRef.current;
  }, [listen]);

  /** Feed a streamed token; the first sentence plays while the rest arrives. */
  const onToken = useCallback(
    (text: string) => {
      if (!voiceModeRef.current && !speakRepliesRef.current) return;
      ensureSpeaker().feed(text);
    },
    [ensureSpeaker],
  );

  /**
   * A tool has started. In a voice conversation the first one of a turn is
   * announced ("Checking your calendar."), so the lookup is not dead air; the
   * answer follows it in the same queue.
   */
  const onToolStart = useCallback(
    (toolName: string, label?: string) => {
      if (!voiceModeRef.current || lookupSaidRef.current || speakerRef.current) return;
      const line = lookupLine(toolName, label);
      if (!line) return;
      lookupSaidRef.current = true;
      ensureSpeaker().say(line, speakLookupLine);
    },
    [ensureSpeaker],
  );

  /** The turn ended; `finalText` covers replies that arrived without tokens. */
  const onDone = useCallback(
    (finalText: string) => {
      setAwaiting(false);
      lookupSaidRef.current = false;
      if (speakerRef.current) speakerRef.current.finish();
      else if ((voiceModeRef.current || speakRepliesRef.current) && finalText) void playWhole(finalText);
      else if (voiceModeRef.current) listen();
    },
    [playWhole, listen],
  );

  /** The turn failed; keep listening so the conversation is not stranded. */
  const onError = useCallback(() => {
    setAwaiting(false);
    lookupSaidRef.current = false;
    speakerRef.current?.cancel();
    speakerRef.current = null;
    setSpeaking(false);
    if (voiceModeRef.current) listen();
  }, [listen]);

  const phase: VoicePhase | null = !voiceMode
    ? null
    : status === "listening"
      ? "listening"
      : status === "transcribing"
        ? "transcribing"
        : speaking
          ? "speaking"
          : pushToTalk && !awaiting
            ? "ready"
            : "thinking";

  return {
    voiceMode, voiceModeRef, phase, error, pushToTalk,
    toggle, exit, interrupt, holdStart, holdEnd, onToken, onToolStart, onDone, onError,
  };
}
