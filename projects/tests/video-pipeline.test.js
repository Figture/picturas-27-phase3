const test = require('node:test');
const assert = require('node:assert/strict');
const {
  imageTools,
  videoPipeline,
  videoOps,
  unsupportedVideoTools,
  validateCompression,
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
