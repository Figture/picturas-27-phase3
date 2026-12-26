const test = require('node:test');
const assert = require('node:assert/strict');
const {
  imageTools,
  videoPipeline,
  videoOps,
  unsupportedVideoTools,
  validateCompression,
  validateAudio,
  validateVideoText,
  validateVideoPipeline,
  insertPipelineTool,
} = require('../utils/video');

test('captions apply to all videos, while images skip them and trim stays targeted', () => {
  const project = {
    imgs: [{ _id: 'a', media_type: 'video' }, { _id: 'b', media_type: 'video' }, { _id: 'c', media_type: 'image' }],
    tools: [
      { position: 2, procedure: 'subtitles', params: {} },
      { position: 0, procedure: 'brightness', params: { brightness: 0.5 } },
      { position: 1, procedure: 'trim', params: { imgId: 'a', start: 0, end: 2 } },
    ],
  };
  assert.deepEqual(imageTools(project).map(t => t.procedure), ['brightness']);
  assert.deepEqual(videoPipeline(project, 'a').map(t => t.procedure), ['brightness', 'trim', 'subtitles']);
  assert.deepEqual(videoPipeline(project, 'b').map(t => t.procedure), ['brightness', 'subtitles']);
  assert.equal(videoOps(project), 5);
  assert.deepEqual(unsupportedVideoTools(project), []);
  project.tools = [project.tools[0]];
  assert.deepEqual(imageTools(project), []);
  assert.equal(videoOps(project), 2);
});

test('compress is video-only, project-wide, counted in videoOps, and inserted before extract_frames', () => {
  const compress = { procedure: 'compress', params: { quality: 'medium' } };
  const extract = { procedure: 'extract_frames', params: { mode: 'count', count: 6, format: 'png' } };
  const ordered = insertPipelineTool([extract], compress);
  assert.deepEqual(ordered.map(t => [t.procedure, t.position]), [['compress', 0], ['extract_frames', 1]]);

  const project = {
    imgs: [
      { _id: 'v1', media_type: 'video' },
      { _id: 'v2', media_type: 'video' },
      { _id: 'img1', media_type: 'image' },
    ],
    tools: [
      { position: 0, procedure: 'brightness', params: { brightness: 1.2 } },
      { position: 1, procedure: 'compress', params: { quality: 'small' } },
    ],
  };
  assert.deepEqual(imageTools(project).map(t => t.procedure), ['brightness']);
  assert.deepEqual(videoPipeline(project, 'v1').map(t => t.procedure), ['brightness', 'compress']);
  assert.deepEqual(videoPipeline(project, 'v2').map(t => t.procedure), ['brightness', 'compress']);
  assert.equal(videoOps(project), 4);
  assert.deepEqual(unsupportedVideoTools(project), []);
  assert.equal(validateVideoPipeline(project.tools), null);
});

test('validateCompression accepts high/medium/small and rejects invalid params or imgId', () => {
  for (const quality of ['high', 'medium', 'small']) {
    assert.equal(validateCompression([{ position: 0, procedure: 'compress', params: { quality } }]), null);
  }
  assert.match(validateCompression([{ position: 0, procedure: 'compress', params: null }]), /parameters/);
  assert.match(validateCompression([{ position: 0, procedure: 'compress', params: { quality: 'ultra' } }]), /high, medium, or small/);
  assert.match(validateCompression([{ position: 0, procedure: 'compress', params: { quality: 'medium', imgId: 'v1' } }]), /all videos/);
});

test('audio is video-only, project-wide, counted in videoOps, and validates modes and ordering', () => {
  const project = {
    imgs: [
      { _id: 'v1', media_type: 'video' },
      { _id: 'v2', media_type: 'video' },
      { _id: 'img1', media_type: 'image' },
    ],
    tools: [
      { position: 0, procedure: 'brightness', params: { brightness: 1.1 } },
      { position: 1, procedure: 'audio', params: { mode: 'remove' } },
    ],
  };
  assert.deepEqual(imageTools(project).map(t => t.procedure), ['brightness']);
  assert.deepEqual(videoPipeline(project, 'v1').map(t => t.procedure), ['brightness', 'audio']);
  assert.equal(videoOps(project), 4);
  assert.deepEqual(unsupportedVideoTools(project), []);
  assert.equal(validateVideoPipeline(project.tools), null);

  // Valid replace
  assert.equal(
    validateAudio([{ position: 0, procedure: 'audio', params: { mode: 'replace', audioFile: 'song.m4a', audioStartSeconds: 1, audioEndSeconds: 5 } }]),
    null
  );
  // Invalid replace (path traversal / missing file / bad extension)
  assert.match(
    validateAudio([{ position: 0, procedure: 'audio', params: { mode: 'replace', audioFile: '../song.m4a' } }]),
    /valid uploaded audio file/
  );
  assert.match(
    validateAudio([{ position: 0, procedure: 'audio', params: { mode: 'replace' } }]),
    /valid uploaded audio file/
  );
  // Invalid imgId
  assert.match(
    validateAudio([{ position: 0, procedure: 'audio', params: { mode: 'remove', imgId: 'v1' } }]),
    /all videos/
  );
  // extract cannot run after remove
  assert.match(
    validateVideoPipeline([
      { position: 0, procedure: 'audio', params: { mode: 'remove' } },
      { position: 1, procedure: 'audio', params: { mode: 'extract' } },
    ]),
    /after audio removal/
  );
  // extract and extract_frames are mutually exclusive
  assert.match(
    validateVideoPipeline([
      { position: 0, procedure: 'audio', params: { mode: 'extract' } },
      { position: 1, procedure: 'extract_frames', params: { mode: 'count', count: 2, format: 'png' } },
    ]),
    /cannot be used together/
  );
  // New effects insert before terminal audio extract
  const audioExtract = { position: 0, procedure: 'audio', params: { mode: 'extract' } };
  const brightness = { procedure: 'brightness', params: { brightness: 1.2 } };
  const reordered = insertPipelineTool([audioExtract], brightness);
  assert.deepEqual(reordered.map(t => [t.procedure, t.position]), [['brightness', 0], ['audio', 1]]);
});

test('video_text is video-only, project-wide, counted in videoOps, validates UTF-8/blocks, and inserts before terminal steps', () => {
  const validBlock = {
    text: 'Olá, PictuRAS! Çãõ €',
    start: 0,
    end: 2.5,
    color: '#FFD700',
    size: 0.06,
    x: 0.5,
    y: 0.85,
    font: 'DejaVu Sans',
    bold: true,
  };
  const textTool = { procedure: 'video_text', params: { mode: 'hardcode', blocks: [validBlock] } };
  const extractFrames = { position: 0, procedure: 'extract_frames', params: { mode: 'count', count: 4, format: 'png' } };
  const extractAudio = { position: 0, procedure: 'audio', params: { mode: 'extract' } };

  assert.deepEqual(
    insertPipelineTool([extractFrames], textTool).map(t => [t.procedure, t.position]),
    [['video_text', 0], ['extract_frames', 1]]
  );
  assert.deepEqual(
    insertPipelineTool([extractAudio], textTool).map(t => [t.procedure, t.position]),
    [['video_text', 0], ['audio', 1]]
  );

  const project = {
    imgs: [
      { _id: 'v1', media_type: 'video' },
      { _id: 'v2', media_type: 'video' },
      { _id: 'img1', media_type: 'image' },
    ],
    tools: [
      { position: 0, procedure: 'brightness', params: { brightness: 1.1 } },
      { position: 1, ...textTool },
    ],
  };
  assert.deepEqual(imageTools(project).map(t => t.procedure), ['brightness']);
  assert.deepEqual(videoPipeline(project, 'v1').map(t => t.procedure), ['brightness', 'video_text']);
  assert.deepEqual(videoPipeline(project, 'v2').map(t => t.procedure), ['brightness', 'video_text']);
  assert.equal(videoOps(project), 4);
  assert.deepEqual(unsupportedVideoTools(project), []);
  assert.equal(validateVideoPipeline(project.tools), null);

  assert.equal(validateVideoText([{ procedure: 'video_text', params: { mode: 'softsub', blocks: [validBlock] } }]), null);
  assert.match(validateVideoText([{ procedure: 'video_text', params: null }]), /parameters/);
  assert.match(validateVideoText([{ procedure: 'video_text', params: { mode: 'burn', blocks: [validBlock] } }]), /hardcode or softsub/);
  assert.match(validateVideoText([{ procedure: 'video_text', params: { mode: 'hardcode', imgId: 'v1', blocks: [validBlock] } }]), /all videos/);
  assert.match(validateVideoText([{ procedure: 'video_text', params: { mode: 'hardcode', blocks: [] } }]), /at least one/);
  assert.match(validateVideoText([{ procedure: 'video_text', params: { mode: 'hardcode', blocks: [{ ...validBlock, text: '   ' }] } }]), /empty/);
  assert.match(validateVideoText([{ procedure: 'video_text', params: { mode: 'hardcode', blocks: [{ ...validBlock, text: 'bad\uD800' }] } }]), /UTF-8/);
  assert.match(validateVideoText([{ procedure: 'video_text', params: { mode: 'hardcode', blocks: [{ ...validBlock, start: 3, end: 2 }] } }]), /0 <= start < end/);
  assert.match(validateVideoText([{ procedure: 'video_text', params: { mode: 'hardcode', blocks: [{ ...validBlock, color: 'yellow' }] } }]), /#RRGGBB/);
  assert.match(validateVideoText([{ procedure: 'video_text', params: { mode: 'hardcode', blocks: [{ ...validBlock, font: 'Unknown' }] } }]), /font/);
});
