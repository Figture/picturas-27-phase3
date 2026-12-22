import { useEffect, useState } from "react";
import { Minimize2 } from "lucide-react";
import { ToolbarButton } from "./toolbar-button";
import { Label } from "../ui/label";
import {
  useCurrentImage,
  useProjectInfo,
  useUnsavedChanges,
} from "@/providers/project-provider";
import { isVideo } from "@/lib/projects";
import { CompressionQuality, CompressToolParams } from "@/lib/tool-types";

const DEFAULT_QUALITY: CompressionQuality = "medium";

const QUALITY_OPTIONS: Array<{
  value: CompressionQuality;
  label: string;
  hint: string;
}> = [
  {
    value: "high",
    label: "High quality (CRF 23)",
    hint: "Minimal quality loss, keeps original resolution and 160 kbps audio.",
  },
  {
    value: "medium",
    label: "Balanced (CRF 28)",
    hint: "Good size reduction with balanced visual quality and 128 kbps audio.",
  },
  {
    value: "small",
    label: "Small file (CRF 32, max 720p)",
    hint: "Strongest compression, caps resolution at 720p and uses 96 kbps audio.",
  },
];

/** Project-wide video compression tool: applies to every video in the project. */
export default function CompressTool({ disabled }: { disabled: boolean }) {
  const [open, setOpen] = useState(false);
  const [quality, setQuality] = useState<CompressionQuality>(DEFAULT_QUALITY);
  const project = useProjectInfo();
  const currentImage = useCurrentImage();
  const { setHasUnsavedChanges } = useUnsavedChanges();

  useEffect(() => {
    const saved = project.tools.find((t) => t.procedure === "compress");
    const savedQuality = (saved?.params as CompressToolParams | undefined)?.quality;
    setQuality(savedQuality ?? DEFAULT_QUALITY);
  }, [open, project.tools]);

  const selectedOption =
    QUALITY_OPTIONS.find((opt) => opt.value === quality) ?? QUALITY_OPTIONS[1];

  return (
    <ToolbarButton
      open={open}
      setOpen={setOpen}
      tool={{ procedure: "compress", params: { quality } }}
      icon={Minimize2}
      label="Compress video"
      disabled={disabled}
      previewDisabled={!currentImage || !isVideo(currentImage)}
      onDefault={() => {
        setQuality(DEFAULT_QUALITY);
        setHasUnsavedChanges(false);
      }}
    >
      <div className="space-y-2 max-w-64">
        <p className="text-xs text-muted-foreground">
          Optimizes every video in this project as MP4 (H.264 + AAC). Images are
          unaffected.
        </p>
        <Label htmlFor="compress-quality">Compression level</Label>
        <select
          id="compress-quality"
          className="w-full rounded border bg-background p-2 text-sm"
          value={quality}
          onChange={(e) => {
            setQuality(e.target.value as CompressionQuality);
            setHasUnsavedChanges(true);
          }}
        >
          {QUALITY_OPTIONS.map((opt) => (
            <option key={opt.value} value={opt.value}>
              {opt.label}
            </option>
          ))}
        </select>
        <p className="text-xs text-muted-foreground">{selectedOption.hint}</p>
        <p className="text-xs text-muted-foreground">
          If a video is already well compressed and cannot be reduced further, the
          original MP4 is preserved.
        </p>
      </div>
    </ToolbarButton>
  );
}
