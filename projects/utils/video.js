// Video support in the projects orchestrator.
// Media type detection, reading the characteristics with ffprobe and
// validation against the profile limits.
const { execFile } = require("child_process");
const fs = require("fs");
const os = require("os");
const path = require("path");
const { v4: uuidv4 } = require("uuid");

// Accepted input containers and codecs
const VIDEO_EXTENSIONS = [".mp4", ".mov", ".webm"];
const VIDEO_MIMES = ["video/mp4", "video/quicktime", "video/webm"];
const ALLOWED_VIDEO_CODECS = ["h264", "hevc", "vp8", "vp9", "av1", "mpeg4"];

// Effects the video worker can apply
const VIDEO_TOOLS = [
  "brightness", "contrast", "saturation", "rotate", "resize",
  "binarization", "cut", "border", "trim", "speed", "subtitles", "compress", "audio", "video_text", "extract_frames",
];
// Effects that only exist for video (images ignore them)
const VIDEO_ONLY_TOOLS = ["trim", "speed", "subtitles", "compress", "audio", "video_text", "extract_frames"];
const COMPRESSION_QUALITIES = ["high", "medium", "small"];
const VIDEO_TEXT_MODES = ["hardcode", "softsub"];
const VIDEO_TEXT_FONTS = [
  "DejaVu Sans",
  "Noto Sans",
  "Noto Serif",
  "Liberation Sans",
  "Liberation Serif",
];
const HEX_COLOR_RE = /^#[0-9A-Fa-f]{6}$/;
const AUDIO_MODES = ["remove", "replace", "extract"];
const AUDIO_EXTENSIONS = [".mp3", ".m4a", ".wav", ".aac", ".ogg", ".flac"];
const AUDIO_MIMES = [
  "audio/mpeg", "audio/mp4", "audio/x-m4a", "audio/m4a",
  "audio/wav", "audio/x-wav", "audio/aac", "audio/ogg", "audio/flac",
];

// Effects that belong to the video they were defined on (params.imgId),
// because their values only make sense for that video
const PER_VIDEO_TOOLS = ["trim", "speed"];

const num = (name, def) => {
  const v = parseFloat(process.env[name]);
  return Number.isFinite(v) ? v : def;
};

// Per-profile limits, configurable through environment variables.
// Anonymous users cannot edit video.
const VIDEO_LIMITS = {
  anonymous: null,
  free: {
    maxDurationS: num("VIDEO_FREE_MAX_DURATION_S", 60),
    maxSizeMB: num("VIDEO_FREE_MAX_SIZE_MB", 100),
    maxWidth: 1920,
    maxHeight: 1080,
  },
  premium: {
    maxDurationS: num("VIDEO_PREMIUM_MAX_DURATION_S", 600),
    maxSizeMB: num("VIDEO_PREMIUM_MAX_SIZE_MB", 1024),
    maxWidth: 3840,
    maxHeight: 2160,
  },
};
const AUDIO_MAX_SIZE_MB = num("AUDIO_MAX_SIZE_MB", 50);

function isAudioFile(originalname, mimetype) {
  const ext = path.extname(originalname || "").toLowerCase();
  return AUDIO_EXTENSIONS.includes(ext) || AUDIO_MIMES.includes((mimetype || "").toLowerCase());
}

function isAudioFilenameSafe(filename) {
  if (typeof filename !== "string" || !filename.trim()) return false;
  const raw = filename.trim();
  if (raw.includes("/") || raw.includes("\\") || raw.includes("..") || path.basename(raw) !== raw) {
    return false;
  }
  return AUDIO_EXTENSIONS.includes(path.extname(raw).toLowerCase());
}

async function probeAudioBuffer(buffer, originalname) {
  const tmp = path.join(os.tmpdir(), `${uuidv4()}${path.extname(originalname || ".m4a")}`);
  fs.writeFileSync(tmp, buffer);
  try {
    const data = await ffprobe(tmp);
    const streams = data.streams || [];
    const audio = streams.find((s) => s.codec_type === "audio");
    if (!audio) throw new Error("The file has no audio stream");
    const duration = parseFloat((data.format || {}).duration || audio.duration || "0");
    return {
      duration: Number.isFinite(duration) ? duration : 0,
      audio_codec: audio.codec_name || null,
      sample_rate: audio.sample_rate ? parseInt(audio.sample_rate, 10) : null,
      channels: audio.channels ? parseInt(audio.channels, 10) : null,
      format_name: (data.format || {}).format_name || "",
      size_bytes: buffer.length,
    };
  } finally {
    fs.rmSync(tmp, { force: true });
  }
}

function isVideoFile(originalname, mimetype) {
  const ext = path.extname(originalname || "").toLowerCase();
  return VIDEO_EXTENSIONS.includes(ext) || (mimetype || "").startsWith("video/");
}

function isVideoMedia(img) {
  return img && img.media_type === "video";
}

// Result name: edited video is always MP4
function videoOutputName(originalname) {
  const base = path.basename(originalname, path.extname(originalname));
  return `${base}.mp4`;
}

function ffprobe(filePath) {
  return new Promise((resolve, reject) => {
    execFile(
      "ffprobe",
      ["-v", "error", "-print_format", "json", "-show_format", "-show_streams", filePath],
      { maxBuffer: 10 * 1024 * 1024 },
      (err, stdout) => {
        if (err) return reject(new Error("Unreadable or corrupted video file"));
        try {
          resolve(JSON.parse(stdout));
        } catch (e) {
          reject(new Error("Unreadable or corrupted video file"));
        }
      }
    );
  });
}

// Reads the characteristics of an in-memory video
async function probeVideoBuffer(buffer, originalname) {
  const tmp = path.join(os.tmpdir(), `${uuidv4()}${path.extname(originalname || ".mp4")}`);
  fs.writeFileSync(tmp, buffer);
  try {
    const data = await ffprobe(tmp);
    const streams = data.streams || [];
    const video = streams.find((s) => s.codec_type === "video");
    const audio = streams.find((s) => s.codec_type === "audio");
    if (!video) throw new Error("The file has no video stream");

    const duration = parseFloat((data.format || {}).duration || video.duration || "0");
    const [n, d] = String(video.avg_frame_rate || video.r_frame_rate || "0/1").split("/");
    const fps = parseFloat(d) ? parseFloat(n) / parseFloat(d) : 0;

    return {
      duration,
      width: video.width,
      height: video.height,
      fps: Math.round(fps * 100) / 100,
      video_codec: video.codec_name,
      audio_codec: audio ? audio.codec_name : null,
      format_name: (data.format || {}).format_name,
      size_bytes: buffer.length,
    };
  } finally {
    fs.rmSync(tmp, { force: true });
  }
}

// Validates a video against the accepted formats and the profile limits.
// Returns null if accepted, or a message with the rejection reason.
function validateVideo(meta, originalname, mimetype, userType) {
  const ext = path.extname(originalname || "").toLowerCase();
  if (!VIDEO_EXTENSIONS.includes(ext) && !VIDEO_MIMES.includes(mimetype)) {
    return `Unsupported video format. Accepted formats: ${VIDEO_EXTENSIONS.join(", ")}`;
  }
  if (!ALLOWED_VIDEO_CODECS.includes(meta.video_codec)) {
    return `Unsupported video codec '${meta.video_codec}'. Accepted codecs: ${ALLOWED_VIDEO_CODECS.join(", ")}`;
  }
  if (!(meta.duration > 0)) {
    return "Could not determine the video duration";
  }

  const limits = VIDEO_LIMITS[userType];
  if (!limits) {
    return "Anonymous users cannot upload videos. Create an account to edit video.";
  }
  if (meta.duration > limits.maxDurationS) {
    return `The video is ${meta.duration.toFixed(1)} s long and your profile limit is ${limits.maxDurationS} s`;
  }
  if (meta.size_bytes > limits.maxSizeMB * 1024 * 1024) {
    return `The video is ${(meta.size_bytes / 1048576).toFixed(1)} MB and your profile limit is ${limits.maxSizeMB} MB`;
  }
  const longSide = Math.max(meta.width, meta.height);
  const shortSide = Math.min(meta.width, meta.height);
  if (longSide > limits.maxWidth || shortSide > limits.maxHeight) {
    return `Resolution ${meta.width}x${meta.height} exceeds your profile limit (${limits.maxWidth}x${limits.maxHeight})`;
  }
  return null;
}

// Pipeline tools that apply to images (video-only tools are skipped)
function imageTools(project) {
  return [...(project.tools || [])]
    .sort((a, b) => (a.position ?? 0) - (b.position ?? 0))
    .filter((t) => !VIDEO_ONLY_TOOLS.includes(t.procedure));
}

// Trim and speed belong to the video they were defined on.
// Every other effect applies to all media of the project.
function appliesToVideo(tool, imgId) {
  if (!PER_VIDEO_TOOLS.includes(tool.procedure)) return true;
  const target = tool.params && tool.params.imgId;
  return !target || String(target) === String(imgId);
}

// The ordered pipeline of one video, sent to the video worker in a single message
function videoPipeline(project, imgId) {
  return [...(project.tools || [])]
    .sort((a, b) => (a.position ?? 0) - (b.position ?? 0))
    .filter((t) => appliesToVideo(t, imgId))
    .map((t) => ({ procedure: t.procedure, params: t.params }));
}

// Pipeline effects that make no sense for video
function unsupportedVideoTools(project) {
  return (project.tools || [])
    .map((t) => t.procedure)
    .filter((p) => !VIDEO_TOOLS.includes(p));
}

// Extraction changes the output from video to images, so it must be terminal.
function validateFrameExtraction(tools) {
  const ordered = [...(tools || [])].sort((a, b) => (a.position ?? 0) - (b.position ?? 0));
  const extractors = ordered.filter((tool) => tool.procedure === "extract_frames");
  if (extractors.length === 0) return null;
  if (extractors.length !== 1) return "Only one frame extraction tool is allowed";
  const tool = extractors[0];
  if (ordered[ordered.length - 1] !== tool) return "Frame extraction must be the last tool in the pipeline";
  const params = tool.params;
  if (!params || typeof params !== "object" || Array.isArray(params)) return "Frame extraction parameters are required";
  if (params.imgId !== undefined) return "Frame extraction applies to all videos, not a single video";
  if (!["count", "interval"].includes(params.mode)) return "Frame extraction mode must be count or interval";
  if (!["png", "jpeg"].includes(params.format)) return "Frame extraction format must be png or jpeg";
  if (params.mode === "count" && (!Number.isInteger(params.count) || params.count < 1 || params.count > 100)) {
    return "Frame count must be an integer between 1 and 100";
  }
  if (params.mode === "interval" && (typeof params.interval !== "number" || !Number.isFinite(params.interval) || params.interval <= 0)) {
    return "Frame interval must be a positive number of seconds";
  }
  return null;
}

// Validate video compression parameters (project-wide, quality in high/medium/small).
function validateCompression(tools) {
  const ordered = [...(tools || [])].sort((a, b) => (a.position ?? 0) - (b.position ?? 0));
  for (const tool of ordered) {
    if (tool.procedure !== "compress") continue;
    const params = tool.params;
    if (!params || typeof params !== "object" || Array.isArray(params)) {
      return "Compression parameters are required";
    }
    if (params.imgId !== undefined && params.imgId !== null) {
      return "Compression applies to all videos, not a single video";
    }
    if (!COMPRESSION_QUALITIES.includes(params.quality)) {
      return "Compression quality must be high, medium, or small";
    }
  }
  return null;
}

function validateAudio(tools) {
  const ordered = [...(tools || [])].sort((a, b) => (a.position ?? 0) - (b.position ?? 0));
  const hasFrameExtraction = ordered.some((t) => t.procedure === "extract_frames");
  const audioExtractors = ordered.filter(
    (t) => t.procedure === "audio" && t.params && t.params.mode === "extract"
  );
  if (hasFrameExtraction && audioExtractors.length > 0) {
    return "Audio extraction and frame extraction cannot be used together";
  }

  let lastRemoveIdx = null;
  for (let i = 0; i < ordered.length; i++) {
    const tool = ordered[i];
    if (tool.procedure !== "audio") continue;
    const params = tool.params;
    if (!params || typeof params !== "object" || Array.isArray(params)) {
      return "Audio parameters are required";
    }
    if (params.imgId !== undefined && params.imgId !== null) {
      return "Audio management applies to all videos, not a single video";
    }
    if (!AUDIO_MODES.includes(params.mode)) {
      return "Audio mode must be remove, replace, or extract";
    }
    if (params.mode === "replace") {
      if (!isAudioFilenameSafe(params.audioFile)) {
        return `Replace mode requires a valid uploaded audio file (${AUDIO_EXTENSIONS.join(", ")})`;
      }
      if (params.audioStartSeconds !== undefined && params.audioStartSeconds !== null && params.audioStartSeconds !== "") {
        const start = Number(params.audioStartSeconds);
        if (!Number.isFinite(start) || start < 0) {
          return "audioStartSeconds must be a non-negative number";
        }
        if (params.audioEndSeconds !== undefined && params.audioEndSeconds !== null && params.audioEndSeconds !== "") {
          const end = Number(params.audioEndSeconds);
          if (!Number.isFinite(end) || end <= start) {
            return "audioEndSeconds must be greater than audioStartSeconds";
          }
        }
      } else if (params.audioEndSeconds !== undefined && params.audioEndSeconds !== null && params.audioEndSeconds !== "") {
        const end = Number(params.audioEndSeconds);
        if (!Number.isFinite(end) || end <= 0) {
          return "audioEndSeconds must be a positive number";
        }
      }
    } else if (params.mode === "remove") {
      lastRemoveIdx = i;
    } else if (params.mode === "extract") {
      if (audioExtractors.length !== 1) {
        return "Only one audio extraction tool is allowed";
      }
      if (i !== ordered.length - 1) {
        return "Audio extraction must be the last tool in the pipeline";
      }
      if (lastRemoveIdx !== null && lastRemoveIdx < i) {
        return "Audio extraction cannot run after audio removal";
      }
    }
  }
  return null;
}

function validateVideoText(tools) {
  const ordered = [...(tools || [])].sort((a, b) => (a.position ?? 0) - (b.position ?? 0));
  for (const tool of ordered) {
    if (tool.procedure !== "video_text") continue;
    const params = tool.params;
    if (!params || typeof params !== "object" || Array.isArray(params)) {
      return "Text overlay parameters are required";
    }
    if (params.imgId !== undefined && params.imgId !== null) {
      return "Text overlay applies to all videos, not a single video";
    }
    const mode = params.mode ?? "hardcode";
    if (!VIDEO_TEXT_MODES.includes(mode)) {
      return "Text overlay mode must be hardcode or softsub";
    }
    if (!Array.isArray(params.blocks) || params.blocks.length === 0) {
      return "Text overlay requires at least one text block";
    }
    for (let i = 0; i < params.blocks.length; i++) {
      const block = params.blocks[i];
      if (!block || typeof block !== "object" || Array.isArray(block)) {
        return `Text block #${i + 1} must be an object`;
      }
      if (typeof block.text !== "string" || block.text.includes("\0")) {
        return `Text block #${i + 1} must have a valid UTF-8 text string`;
      }
      if (Buffer.from(block.text, "utf8").toString("utf8") !== block.text) {
        return `Text block #${i + 1} contains invalid UTF-8 characters`;
      }
      if (!block.text.trim()) {
        return `Text block #${i + 1} cannot be empty`;
      }
      const start = Number(block.start);
      const end = Number(block.end);
      if (!Number.isFinite(start) || !Number.isFinite(end) || start < 0 || end <= start) {
        return `Text block #${i + 1} must have valid times with 0 <= start < end`;
      }
      if (block.color !== undefined && block.color !== null && block.color !== "") {
        if (typeof block.color !== "string" || !HEX_COLOR_RE.test(block.color)) {
          return `Text block #${i + 1} color must be a #RRGGBB hex string`;
        }
      }
      if (block.size !== undefined && block.size !== null) {
        const size = Number(block.size);
        if (!Number.isFinite(size) || size < 0.01 || size > 0.5) {
          return `Text block #${i + 1} size must be between 0.01 and 0.5`;
        }
      }
      if (block.x !== undefined && block.x !== null) {
        const x = Number(block.x);
        if (!Number.isFinite(x) || x < 0 || x > 1) {
          return `Text block #${i + 1} x position must be between 0 and 1`;
        }
      }
      if (block.y !== undefined && block.y !== null) {
        const y = Number(block.y);
        if (!Number.isFinite(y) || y < 0 || y > 1) {
          return `Text block #${i + 1} y position must be between 0 and 1`;
        }
      }
      if (block.font !== undefined && block.font !== null && block.font !== "") {
        if (!VIDEO_TEXT_FONTS.includes(block.font)) {
          return `Text block #${i + 1} font must be one of: ${VIDEO_TEXT_FONTS.join(", ")}`;
        }
      }
    }
  }
  return null;
}

function validateVideoPipeline(tools) {
  return (
    validateFrameExtraction(tools) ||
    validateCompression(tools) ||
    validateAudio(tools) ||
    validateVideoText(tools)
  );
}

// Newly added effects run before a terminal extractor (extract_frames or audio extract),
// regardless of client position.
function insertPipelineTool(tools, tool) {
  const ordered = [...(tools || [])].sort((a, b) => (a.position ?? 0) - (b.position ?? 0));
  const isTerminal = (item) =>
    item.procedure === "extract_frames" ||
    (item.procedure === "audio" && item.params && item.params.mode === "extract");
  const terminal = ordered.findIndex(isTerminal);
  ordered.splice(terminal < 0 || isTerminal(tool) ? ordered.length : terminal, 0, tool);
  return ordered.map((item, position) => ({ ...(item.toObject ? item.toObject() : item), position }));
}

// One operation per applied effect, per video, regardless of duration
function videoOps(project) {
  return (project.imgs || [])
    .filter(isVideoMedia)
    .reduce((acc, img) => acc + videoPipeline(project, img._id).length, 0);
}

module.exports = {
  VIDEO_LIMITS,
  VIDEO_TOOLS,
  VIDEO_ONLY_TOOLS,
  COMPRESSION_QUALITIES,
  AUDIO_MODES,
  AUDIO_EXTENSIONS,
  AUDIO_MAX_SIZE_MB,
  VIDEO_TEXT_MODES,
  VIDEO_TEXT_FONTS,
  isVideoFile,
  isVideoMedia,
  isAudioFile,
  videoOutputName,
  probeVideoBuffer,
  probeAudioBuffer,
  validateVideo,
  imageTools,
  videoPipeline,
  unsupportedVideoTools,
  videoOps,
  validateFrameExtraction,
  validateCompression,
  validateAudio,
  validateVideoText,
  validateVideoPipeline,
  insertPipelineTool,
};
