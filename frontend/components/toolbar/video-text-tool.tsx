import { useEffect, useState } from "react";
import { Plus, Trash2, Type } from "lucide-react";
import { ToolbarButton } from "./toolbar-button";
import { Label } from "../ui/label";
import { Input } from "../ui/input";
import { Button } from "../ui/button";
import {
  useCurrentImage,
  useProjectInfo,
  useUnsavedChanges,
} from "@/providers/project-provider";
import { isVideo } from "@/lib/projects";
import {
  VideoTextBlock,
  VideoTextMode,
  VideoTextToolParams,
} from "@/lib/tool-types";

const DEFAULT_MODE: VideoTextMode = "hardcode";
const FONTS = [
  "DejaVu Sans",
  "Noto Sans",
  "Noto Serif",
  "Liberation Sans",
  "Liberation Serif",
];
const HEX_COLOR_RE = /^#[0-9A-Fa-f]{6}$/;

const MODE_OPTIONS: Array<{
  value: VideoTextMode;
  label: string;
  hint: string;
}> = [
  {
    value: "hardcode",
    label: "Burn into video (ASS)",
    hint: "Renders styled text directly into video frames via libass.",
  },
  {
    value: "softsub",
    label: "Selectable subtitles (SRT)",
    hint: "Embeds a selectable mov_text track (language: por) inside the MP4.",
  },
];

const POSITION_PRESETS: Array<{ label: string; x: number; y: number }> = [
  { label: "Top", x: 0.5, y: 0.15 },
  { label: "Center", x: 0.5, y: 0.5 },
  { label: "Bottom", x: 0.5, y: 0.85 },
];

function defaultBlock(): VideoTextBlock {
  return {
    text: "",
    start: 0,
    end: 3,
    color: "#FFFFFF",
    size: 0.06,
    x: 0.5,
    y: 0.85,
    font: "DejaVu Sans",
    bold: false,
  };
}

function normalizeBlock(block: VideoTextBlock): VideoTextBlock {
  return {
    text: block.text ?? "",
    start: Number.isFinite(Number(block.start)) ? Number(block.start) : 0,
    end: Number.isFinite(Number(block.end)) ? Number(block.end) : 3,
    color: block.color && HEX_COLOR_RE.test(block.color) ? block.color : "#FFFFFF",
    size: Number.isFinite(Number(block.size)) ? Number(block.size) : 0.06,
    x: Number.isFinite(Number(block.x)) ? Number(block.x) : 0.5,
    y: Number.isFinite(Number(block.y)) ? Number(block.y) : 0.85,
    font: block.font && FONTS.includes(block.font) ? block.font : "DejaVu Sans",
    bold: Boolean(block.bold),
  };
}

function isBlockValid(block: VideoTextBlock): boolean {
  if (!block.text || !block.text.trim() || block.text.includes("\0")) return false;
  if (!Number.isFinite(block.start) || !Number.isFinite(block.end)) return false;
  if (block.start < 0 || block.end <= block.start) return false;
  if (!block.color || !HEX_COLOR_RE.test(block.color)) return false;
  const size = block.size ?? 0.06;
  const x = block.x ?? 0.5;
  const y = block.y ?? 0.85;
  if (!Number.isFinite(size) || size < 0.01 || size > 0.5) return false;
  if (!Number.isFinite(x) || x < 0 || x > 1) return false;
  if (!Number.isFinite(y) || y < 0 || y > 1) return false;
  return true;
}

/** Project-wide video text overlay tool: hardcode (ASS) or softsub (SRT/mov_text). */
export default function VideoTextTool({ disabled }: { disabled: boolean }) {
  const [open, setOpen] = useState(false);
  const [mode, setMode] = useState<VideoTextMode>(DEFAULT_MODE);
  const [blocks, setBlocks] = useState<VideoTextBlock[]>([defaultBlock()]);

  const project = useProjectInfo();
  const currentImage = useCurrentImage();
  const { setHasUnsavedChanges } = useUnsavedChanges();

  useEffect(() => {
    if (!open) return;
    const saved = project.tools.find((t) => t.procedure === "video_text");
    const params = saved?.params as VideoTextToolParams | undefined;
    setMode(params?.mode === "softsub" ? "softsub" : DEFAULT_MODE);
    if (params?.blocks && params.blocks.length > 0) {
      setBlocks(params.blocks.map(normalizeBlock));
    } else {
      setBlocks([defaultBlock()]);
    }
  }, [open, project.tools]);

  const updateBlock = (index: number, patch: Partial<VideoTextBlock>) => {
    setBlocks((prev) =>
      prev.map((block, i) => (i === index ? { ...block, ...patch } : block)),
    );
    setHasUnsavedChanges(true);
  };

  const addBlock = () => {
    setBlocks((prev) => [...prev, defaultBlock()]);
    setHasUnsavedChanges(true);
  };

  const removeBlock = (index: number) => {
    setBlocks((prev) => (prev.length > 1 ? prev.filter((_, i) => i !== index) : prev));
    setHasUnsavedChanges(true);
  };

  const selectedOption =
    MODE_OPTIONS.find((opt) => opt.value === mode) ?? MODE_OPTIONS[0];
  const invalid = blocks.length === 0 || blocks.some((b) => !isBlockValid(b));

  const payloadBlocks: VideoTextBlock[] = blocks.map((b) => ({
    text: b.text,
    start: Number(b.start),
    end: Number(b.end),
    color: b.color ?? "#FFFFFF",
    size: Number(b.size ?? 0.06),
    x: Number(b.x ?? 0.5),
    y: Number(b.y ?? 0.85),
    font: b.font ?? "DejaVu Sans",
    bold: Boolean(b.bold),
  }));

  return (
    <ToolbarButton
      open={open}
      setOpen={setOpen}
      tool={{
        procedure: "video_text",
        params: { mode, blocks: payloadBlocks },
      }}
      icon={Type}
      label="Overlay text"
      contentClassName="w-80 max-w-[90vw]"
      disabled={disabled}
      saveDisabled={invalid}
      previewDisabled={!currentImage || !isVideo(currentImage) || invalid}
      onDefault={() => {
        setMode(DEFAULT_MODE);
        setBlocks([defaultBlock()]);
        setHasUnsavedChanges(false);
      }}
    >
      <div className="space-y-3 w-full min-w-0 max-h-96 overflow-y-auto overflow-x-hidden pr-1">
        <p className="text-xs text-muted-foreground break-words">
          Adds text overlays to every video in this project. Images are unaffected.
          Audio is preserved without re-encoding.
        </p>

        <div className="space-y-1 min-w-0">
          <Label htmlFor="video-text-mode">Overlay mode</Label>
          <select
            id="video-text-mode"
            className="w-full min-w-0 rounded border bg-background p-2 text-sm"
            value={mode}
            onChange={(e) => {
              setMode(e.target.value as VideoTextMode);
              setHasUnsavedChanges(true);
            }}
          >
            {MODE_OPTIONS.map((opt) => (
              <option key={opt.value} value={opt.value}>
                {opt.label}
              </option>
            ))}
          </select>
          <p className="text-xs text-muted-foreground break-words">{selectedOption.hint}</p>
        </div>

        <div className="space-y-2 min-w-0">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <Label className="text-xs">Text blocks ({blocks.length})</Label>
            <Button
              type="button"
              variant="outline"
              size="sm"
              className="h-7 shrink-0 px-2 text-xs"
              onClick={addBlock}
            >
              <Plus className="mr-1 h-3 w-3" />
              Add block
            </Button>
          </div>

          {blocks.map((block, index) => (
            <div key={index} className="space-y-2 min-w-0 rounded border p-2">
              <div className="flex items-center justify-between">
                <span className="text-xs font-medium">Block #{index + 1}</span>
                {blocks.length > 1 && (
                  <Button
                    type="button"
                    variant="ghost"
                    size="icon"
                    className="h-6 w-6 text-red-500"
                    onClick={() => removeBlock(index)}
                    aria-label={`Remove block ${index + 1}`}
                  >
                    <Trash2 className="h-3 w-3" />
                  </Button>
                )}
              </div>

              <div>
                <Label htmlFor={`video-text-content-${index}`} className="text-xs">
                  Text (UTF-8)
                </Label>
                <textarea
                  id={`video-text-content-${index}`}
                  className="w-full rounded border bg-background p-1.5 text-sm"
                  rows={2}
                  placeholder="Hello, PictuRAS!"
                  value={block.text}
                  onChange={(e) => updateBlock(index, { text: e.target.value })}
                />
              </div>

              <div className="grid grid-cols-2 gap-2">
                <div>
                  <Label htmlFor={`video-text-start-${index}`} className="text-xs">
                    Start (s)
                  </Label>
                  <Input
                    id={`video-text-start-${index}`}
                    type="number"
                    min={0}
                    step="0.1"
                    value={block.start}
                    onChange={(e) =>
                      updateBlock(index, { start: Number(e.target.value) })
                    }
                  />
                </div>
                <div>
                  <Label htmlFor={`video-text-end-${index}`} className="text-xs">
                    End (s)
                  </Label>
                  <Input
                    id={`video-text-end-${index}`}
                    type="number"
                    min={0}
                    step="0.1"
                    value={block.end}
                    onChange={(e) =>
                      updateBlock(index, { end: Number(e.target.value) })
                    }
                  />
                </div>
              </div>

              {mode === "hardcode" && (
                <div className="space-y-2 pt-1">
                  <div className="grid grid-cols-2 gap-2">
                    <div>
                      <Label htmlFor={`video-text-color-${index}`} className="text-xs">
                        Color
                      </Label>
                      <Input
                        id={`video-text-color-${index}`}
                        type="color"
                        className="h-8 p-1"
                        value={block.color ?? "#FFFFFF"}
                        onChange={(e) => updateBlock(index, { color: e.target.value })}
                      />
                    </div>
                    <div>
                      <Label htmlFor={`video-text-size-${index}`} className="text-xs">
                        Size (0.01–0.5)
                      </Label>
                      <Input
                        id={`video-text-size-${index}`}
                        type="number"
                        min={0.01}
                        max={0.5}
                        step="0.01"
                        value={block.size ?? 0.06}
                        onChange={(e) =>
                          updateBlock(index, { size: Number(e.target.value) })
                        }
                      />
                    </div>
                  </div>

                  <div className="grid grid-cols-2 gap-2">
                    <div>
                      <Label htmlFor={`video-text-font-${index}`} className="text-xs">
                        Font
                      </Label>
                      <select
                        id={`video-text-font-${index}`}
                        className="w-full rounded border bg-background p-1.5 text-xs"
                        value={block.font ?? "DejaVu Sans"}
                        onChange={(e) => updateBlock(index, { font: e.target.value })}
                      >
                        {FONTS.map((font) => (
                          <option key={font} value={font}>
                            {font}
                          </option>
                        ))}
                      </select>
                    </div>
                    <div className="flex items-end pb-1.5">
                      <label className="flex items-center gap-1.5 text-xs cursor-pointer">
                        <input
                          type="checkbox"
                          checked={Boolean(block.bold)}
                          onChange={(e) =>
                            updateBlock(index, { bold: e.target.checked })
                          }
                        />
                        Bold
                      </label>
                    </div>
                  </div>

                  <div className="flex items-center gap-1">
                    {POSITION_PRESETS.map((preset) => (
                      <Button
                        key={preset.label}
                        type="button"
                        variant="outline"
                        size="sm"
                        className="h-6 flex-1 px-1 text-[11px]"
                        onClick={() =>
                          updateBlock(index, { x: preset.x, y: preset.y })
                        }
                      >
                        {preset.label}
                      </Button>
                    ))}
                  </div>

                  <div className="grid grid-cols-2 gap-2">
                    <div>
                      <Label htmlFor={`video-text-x-${index}`} className="text-xs">
                        X (0–1)
                      </Label>
                      <Input
                        id={`video-text-x-${index}`}
                        type="number"
                        min={0}
                        max={1}
                        step="0.05"
                        value={block.x ?? 0.5}
                        onChange={(e) =>
                          updateBlock(index, { x: Number(e.target.value) })
                        }
                      />
                    </div>
                    <div>
                      <Label htmlFor={`video-text-y-${index}`} className="text-xs">
                        Y (0–1)
                      </Label>
                      <Input
                        id={`video-text-y-${index}`}
                        type="number"
                        min={0}
                        max={1}
                        step="0.05"
                        value={block.y ?? 0.85}
                        onChange={(e) =>
                          updateBlock(index, { y: Number(e.target.value) })
                        }
                      />
                    </div>
                  </div>
                </div>
              )}
            </div>
          ))}
        </div>
      </div>
    </ToolbarButton>
  );
}
