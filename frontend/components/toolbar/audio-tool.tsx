import { useEffect, useRef, useState } from "react";
import { Volume2 } from "lucide-react";
import { useSearchParams } from "next/navigation";
import { ToolbarButton } from "./toolbar-button";
import { Label } from "../ui/label";
import { Input } from "../ui/input";
import {
  useCurrentImage,
  useProjectInfo,
  useUnsavedChanges,
} from "@/providers/project-provider";
import { useSession } from "@/providers/session-provider";
import { isVideo, uploadProjectAudio } from "@/lib/projects";
import { AudioMode, AudioToolParams } from "@/lib/tool-types";
import { useToast } from "@/hooks/use-toast";

const DEFAULT_MODE: AudioMode = "remove";

const MODE_OPTIONS: Array<{
  value: AudioMode;
  label: string;
  hint: string;
}> = [
  {
    value: "remove",
    label: "Remove audio",
    hint: "Strips the audio track from every video without re-encoding video.",
  },
  {
    value: "replace",
    label: "Replace audio",
    hint: "Replaces audio on every video with an uploaded track synced to video duration.",
  },
  {
    value: "extract",
    label: "Extract audio (.m4a)",
    hint: "Terminal step: outputs an AAC .m4a file per video (cannot follow remove or combine with extract_frames).",
  },
];

/** Project-wide video audio management tool: remove, replace, or extract audio. */
export default function AudioTool({ disabled }: { disabled: boolean }) {
  const [open, setOpen] = useState(false);
  const [mode, setMode] = useState<AudioMode>(DEFAULT_MODE);
  const [audioFile, setAudioFile] = useState<string | undefined>(undefined);
  const [uploadedName, setUploadedName] = useState<string>("");
  const [uploading, setUploading] = useState(false);
  const [audioStart, setAudioStart] = useState<string>("0");
  const [audioEnd, setAudioEnd] = useState<string>("");
  // Keep the toolbar dropdown open while the native OS file picker or upload is active.
  const filePickerOpenRef = useRef(false);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const uploadingRef = useRef(false);
  const wasOpenRef = useRef(false);

  const searchParams = useSearchParams();
  const project = useProjectInfo();
  const currentImage = useCurrentImage();
  const session = useSession();
  const { toast } = useToast();
  const { setHasUnsavedChanges } = useUnsavedChanges();

  const ownerId = searchParams.get("owner") ?? session.user._id;
  const shareId = searchParams.get("share") ?? undefined;

  useEffect(() => {
    const justOpened = open && !wasOpenRef.current;
    wasOpenRef.current = open;
    if (!justOpened || filePickerOpenRef.current || uploadingRef.current) return;
    const saved = project.tools.find((t) => t.procedure === "audio");
    const params = saved?.params as AudioToolParams | undefined;
    setMode(params?.mode ?? DEFAULT_MODE);
    setAudioFile(params?.audioFile);
    setAudioStart(
      params?.audioStartSeconds !== undefined ? String(params.audioStartSeconds) : "0",
    );
    setAudioEnd(
      params?.audioEndSeconds !== undefined ? String(params.audioEndSeconds) : "",
    );
  }, [open, project.tools]);

  // If the user cancels the native file picker, release the lock once window focus returns.
  useEffect(() => {
    const input = fileInputRef.current;
    const releaseIfIdle = () => {
      setTimeout(() => {
        if (!uploadingRef.current) {
          filePickerOpenRef.current = false;
        }
      }, 300);
    };
    const handleCancel = () => {
      filePickerOpenRef.current = false;
    };
    window.addEventListener("focus", releaseIfIdle);
    input?.addEventListener("cancel", handleCancel);
    return () => {
      window.removeEventListener("focus", releaseIfIdle);
      input?.removeEventListener("cancel", handleCancel);
    };
  }, [mode]);

  const handleFileChange = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file) {
      filePickerOpenRef.current = false;
      return;
    }
    filePickerOpenRef.current = true;
    uploadingRef.current = true;
    setUploading(true);
    try {
      const uploaded = await uploadProjectAudio({
        userId: session.user._id,
        projectId: project._id,
        token: session.token,
        file,
        ownerId,
        shareId,
      });
      setAudioFile(uploaded.audioFile);
      setUploadedName(file.name);
      setHasUnsavedChanges(true);
      setOpen(true);
      toast({
        title: "Audio uploaded",
        description: `${file.name} (${uploaded.duration.toFixed(1)} s)`,
      });
    } catch (err: any) {
      const msg =
        err?.response?.data ??
        err?.message ??
        "Could not upload the selected audio file";
      toast({
        title: "Audio upload failed",
        description: typeof msg === "string" ? msg : JSON.stringify(msg),
        variant: "destructive",
      });
    } finally {
      uploadingRef.current = false;
      setUploading(false);
      // Allow clicking outside to close again after the user sees the loaded state.
      setTimeout(() => {
        if (!uploadingRef.current) {
          filePickerOpenRef.current = false;
        }
      }, 0);
    }
  };

  const selectedOption =
    MODE_OPTIONS.find((opt) => opt.value === mode) ?? MODE_OPTIONS[0];

  const buildParams = (): AudioToolParams => {
    if (mode !== "replace") return { mode };
    const startNum = Number(audioStart);
    const params: AudioToolParams = {
      mode: "replace",
      audioFile,
      audioStartSeconds: Number.isFinite(startNum) && startNum >= 0 ? startNum : 0,
    };
    if (audioEnd.trim() !== "") {
      const endNum = Number(audioEnd);
      if (Number.isFinite(endNum) && endNum > 0) {
        params.audioEndSeconds = endNum;
      }
    }
    return params;
  };

  const missingReplacement = mode === "replace" && !audioFile;

  return (
    <ToolbarButton
      open={open}
      setOpen={setOpen}
      tool={{ procedure: "audio", params: buildParams() }}
      icon={Volume2}
      label="Manage audio"
      disabled={disabled}
      keepOpenRef={filePickerOpenRef}
      saveDisabled={missingReplacement || uploading}
      previewDisabled={
        !currentImage || !isVideo(currentImage) || missingReplacement || uploading
      }
      onDefault={() => {
        setMode(DEFAULT_MODE);
        setAudioFile(undefined);
        setUploadedName("");
        setAudioStart("0");
        setAudioEnd("");
        setHasUnsavedChanges(false);
      }}
    >
      <div className="space-y-2 max-w-64">
        <p className="text-xs text-muted-foreground">
          Applies to every video in this project. Images are unaffected.
        </p>
        <Label htmlFor="audio-mode">Audio action</Label>
        <select
          id="audio-mode"
          className="w-full rounded border bg-background p-2 text-sm"
          value={mode}
          onChange={(e) => {
            setMode(e.target.value as AudioMode);
            setHasUnsavedChanges(true);
          }}
        >
          {MODE_OPTIONS.map((opt) => (
            <option key={opt.value} value={opt.value}>
              {opt.label}
            </option>
          ))}
        </select>
        <p className="text-xs text-muted-foreground">{selectedOption.hint}</p>

        {mode === "replace" && (
          <div className="space-y-2 pt-1">
            <Label htmlFor="audio-replacement-file">Replacement audio file</Label>
            <Input
              ref={fileInputRef}
              id="audio-replacement-file"
              type="file"
              accept=".mp3,.m4a,.wav,.aac,.ogg,.flac,audio/*"
              disabled={uploading}
              onClick={() => {
                filePickerOpenRef.current = true;
              }}
              onChange={handleFileChange}
            />
            {uploading && (
              <p className="text-xs text-muted-foreground">Uploading audio…</p>
            )}
            {audioFile && !uploading && (
              <p className="text-xs text-emerald-600 truncate">
                Ready: {uploadedName || audioFile}
              </p>
            )}
            <div className="grid grid-cols-2 gap-2">
              <div>
                <Label htmlFor="audio-start" className="text-xs">
                  Start (s)
                </Label>
                <Input
                  id="audio-start"
                  type="number"
                  min={0}
                  step="0.1"
                  value={audioStart}
                  onChange={(e) => {
                    setAudioStart(e.target.value);
                    setHasUnsavedChanges(true);
                  }}
                />
              </div>
              <div>
                <Label htmlFor="audio-end" className="text-xs">
                  End (s, opt.)
                </Label>
                <Input
                  id="audio-end"
                  type="number"
                  min={0}
                  step="0.1"
                  placeholder="full"
                  value={audioEnd}
                  onChange={(e) => {
                    setAudioEnd(e.target.value);
                    setHasUnsavedChanges(true);
                  }}
                />
              </div>
            </div>
          </div>
        )}
      </div>
    </ToolbarButton>
  );
}
