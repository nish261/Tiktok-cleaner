#!/usr/bin/env python3
"""Flask web UI for detect_text_v1.py — image + video support"""

import os, sys, base64, tempfile, subprocess, glob, shutil, uuid
from flask import Flask, request, jsonify, send_file
from PIL import Image

sys.path.insert(0, os.path.dirname(__file__))
import detect_text_v1 as dtv
import pytesseract

app = Flask(__name__)
VIDEO_STORE = {}   # token -> file path
VIDEO_EXTS  = {'.mp4', '.mov', '.avi', '.mkv', '.webm', '.m4v'}

# ── helpers ───────────────────────────────────────────────────────────────────

def is_video(filename):
    return os.path.splitext((filename or '').lower())[1] in VIDEO_EXTS

def get_fps(video_path):
    try:
        r = subprocess.run(
            ['ffprobe', '-v', 'quiet', '-select_streams', 'v:0',
             '-show_entries', 'stream=r_frame_rate',
             '-of', 'default=noprint_wrappers=1:nokey=1', video_path],
            capture_output=True, text=True, check=True)
        raw = r.stdout.strip()
        if '/' in raw:
            a, b = raw.split('/')
            return float(a) / float(b)
        return float(raw)
    except:
        return 30.0

def extract_frames(video_path, out_dir, sample_fps=None):
    vf = ['-vf', f'fps={sample_fps}'] if sample_fps else []
    subprocess.run(
        ['ffmpeg', '-i', video_path] + vf +
        [os.path.join(out_dir, 'frame_%05d.jpg'), '-y', '-loglevel', 'error'],
        check=True)

def reassemble_video(frames_dir, fps, output_path):
    subprocess.run(
        ['ffmpeg', '-r', str(fps),
         '-i', os.path.join(frames_dir, 'frame_%05d.jpg'),
         '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-crf', '18',
         output_path, '-y', '-loglevel', 'error'],
        check=True)

def ocr_words(img):
    data = pytesseract.image_to_data(img, output_type=pytesseract.Output.DICT)
    words = []
    for i in range(len(data['text'])):
        t = data['text'][i].strip()
        c = int(data['conf'][i])
        if t and c > 20:
            words.append({'text': t, 'conf': c,
                'x': data['left'][i], 'y': data['top'][i],
                'w': data['width'][i], 'h': data['height'][i]})
    return words

# ── routes ────────────────────────────────────────────────────────────────────

@app.route('/')
def index():
    return HTML

@app.route('/api/detect', methods=['POST'])
def api_detect():
    if 'image' not in request.files:
        return jsonify(error='No file provided'), 400
    f = request.files['image']
    ext = os.path.splitext(f.filename or 'img.png')[1] or '.png'

    with tempfile.NamedTemporaryFile(suffix=ext, delete=False) as tmp:
        tmp_path = tmp.name
        f.save(tmp_path)

    try:
        if is_video(f.filename):
            sample_fps = float(request.form.get('sample_fps', 1))
            frames_dir = tempfile.mkdtemp()
            extract_frames(tmp_path, frames_dir, sample_fps=sample_fps)
            frame_files = sorted(glob.glob(os.path.join(frames_dir, '*.jpg')))
            if not frame_files:
                return jsonify(error='Could not extract frames from video'), 500

            # aggregate words across all frames
            word_map = {}  # text -> {max_conf, frame_count}
            for fp in frame_files:
                img = Image.open(fp)
                for w in ocr_words(img):
                    key = w['text'].lower()
                    if key not in word_map:
                        word_map[key] = {'text': w['text'], 'conf': w['conf'], 'frames': 1}
                    else:
                        word_map[key]['conf'] = max(word_map[key]['conf'], w['conf'])
                        word_map[key]['frames'] += 1

            words = sorted(word_map.values(), key=lambda x: -x['frames'])

            # annotate first frame for preview
            out_path = os.path.join(frames_dir, 'preview.jpg')
            dtv.detect(frame_files[0], out_path)
            with open(out_path, 'rb') as fh:
                preview_b64 = base64.b64encode(fh.read()).decode()

            shutil.rmtree(frames_dir, ignore_errors=True)
            return jsonify(type='video', image=preview_b64, words=words,
                           frame_count=len(frame_files), sample_fps=sample_fps)
        else:
            out_path = tmp_path.replace(ext, '_detected.jpg')
            words = ocr_words(Image.open(tmp_path))
            dtv.detect(tmp_path, out_path)
            with open(out_path, 'rb') as fh:
                img_b64 = base64.b64encode(fh.read()).decode()
            return jsonify(type='image', image=img_b64, words=words)
    except Exception as e:
        return jsonify(error=str(e)), 500
    finally:
        for p in [tmp_path, tmp_path.replace(ext, '_detected.jpg')]:
            try: os.unlink(p)
            except: pass

@app.route('/api/crazy', methods=['POST'])
def api_crazy():
    if 'image' not in request.files:
        return jsonify(error='No file provided'), 400
    f = request.files['image']
    words_raw = request.form.get('words', '')
    target_words = [w.strip().strip('"\'') for w in words_raw.split(',') if w.strip()]
    if not target_words:
        return jsonify(error='No target words provided'), 400
    passes  = int(request.form.get('passes', 2))
    padding = int(request.form.get('padding', 3))
    ext = os.path.splitext(f.filename or 'img.png')[1] or '.png'

    with tempfile.NamedTemporaryFile(suffix=ext, delete=False) as tmp:
        tmp_path = tmp.name
        f.save(tmp_path)

    try:
        if is_video(f.filename):
            original_fps = get_fps(tmp_path)
            frames_dir = tempfile.mkdtemp()
            out_frames_dir = tempfile.mkdtemp()
            extract_frames(tmp_path, frames_dir)  # all frames
            frame_files = sorted(glob.glob(os.path.join(frames_dir, '*.jpg')))
            if not frame_files:
                return jsonify(error='Could not extract frames'), 500

            for i, fp in enumerate(frame_files):
                fname = os.path.basename(fp)
                out_fp = os.path.join(out_frames_dir, fname)
                dtv.crazy(fp, target_words, passes, out_fp, padding)

            token = str(uuid.uuid4())
            out_video = os.path.join(tempfile.gettempdir(), f'crazy_{token}.mp4')
            reassemble_video(out_frames_dir, original_fps, out_video)
            VIDEO_STORE[token] = out_video
            shutil.rmtree(frames_dir, ignore_errors=True)
            shutil.rmtree(out_frames_dir, ignore_errors=True)

            # check last frame for word status
            last_out = sorted(glob.glob(os.path.join(out_frames_dir, '*.jpg')))
            final_text = pytesseract.image_to_string(
                Image.open(frame_files[-1]).convert('RGB')).lower()
            results = [{'word': w, 'bypassed': w.lower().rstrip(':.') not in final_text}
                       for w in target_words]
            return jsonify(type='video', download_url=f'/api/video/{token}', results=results)
        else:
            out_path = tmp_path.replace(ext, '_crazy.jpg')
            dtv.crazy(tmp_path, target_words, passes, out_path, padding)
            final_text = pytesseract.image_to_string(
                Image.open(out_path).convert('RGB')).lower()
            results = [{'word': w, 'bypassed': w.lower().rstrip(':.') not in final_text}
                       for w in target_words]
            with open(out_path, 'rb') as fh:
                img_b64 = base64.b64encode(fh.read()).decode()
            return jsonify(type='image', image=img_b64, results=results)
    except Exception as e:
        return jsonify(error=str(e)), 500
    finally:
        for p in [tmp_path, tmp_path.replace(ext, '_crazy.jpg')]:
            try: os.unlink(p)
            except: pass

@app.route('/api/video/<token>')
def serve_video(token):
    path = VIDEO_STORE.get(token)
    if not path or not os.path.exists(path):
        return 'Not found', 404
    return send_file(path, mimetype='video/mp4', as_attachment=True,
                     download_name='crazy_clean.mp4')

# ── HTML ──────────────────────────────────────────────────────────────────────

HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Text Detect / Crazy Clean</title>
<style>
  *, *::before, *::after { box-sizing: border-box; margin: 0; padding: 0; }
  body { background: #0d0d0d; color: #e0e0e0; font-family: 'Segoe UI', system-ui, sans-serif; min-height: 100vh; padding: 32px 16px; }
  h1 { text-align: center; font-size: 1.6rem; color: #fff; margin-bottom: 8px; }
  .subtitle { text-align: center; color: #666; font-size: .85rem; margin-bottom: 32px; }
  .container { max-width: 900px; margin: 0 auto; }
  .tabs { display: flex; gap: 8px; margin-bottom: 24px; }
  .tab { flex: 1; padding: 12px; border: 1px solid #333; border-radius: 8px; background: #1a1a1a; color: #888; cursor: pointer; font-size: .9rem; text-align: center; transition: all .2s; }
  .tab.active { background: #1e3a2f; border-color: #2ecc71; color: #2ecc71; }
  .tab:hover:not(.active) { border-color: #555; color: #ccc; }
  .panel { display: none; }
  .panel.active { display: block; }
  .drop-zone { border: 2px dashed #333; border-radius: 12px; padding: 48px 32px; text-align: center; cursor: pointer; transition: all .2s; background: #111; position: relative; }
  .drop-zone:hover, .drop-zone.over { border-color: #2ecc71; background: #0f1f18; }
  .drop-zone input[type=file] { position: absolute; inset: 0; opacity: 0; cursor: pointer; }
  .drop-icon { font-size: 2.5rem; margin-bottom: 12px; }
  .drop-text { color: #666; font-size: .9rem; }
  .drop-text span { color: #2ecc71; }
  .file-type-badge { display: inline-block; margin-top: 8px; padding: 3px 10px; border-radius: 20px; font-size: .75rem; font-weight: 600; }
  .file-type-badge.image { background: #1a2a3a; color: #3498db; border: 1px solid #3498db; }
  .file-type-badge.video { background: #2a1a3a; color: #9b59b6; border: 1px solid #9b59b6; }
  .preview { margin-top: 16px; }
  .preview img, .preview video { max-width: 100%; border-radius: 8px; border: 1px solid #222; display: block; }
  .controls { margin-top: 20px; display: flex; flex-direction: column; gap: 12px; }
  label { font-size: .82rem; color: #888; margin-bottom: 4px; display: block; }
  input[type=text], input[type=number] { width: 100%; padding: 10px 12px; background: #1a1a1a; border: 1px solid #333; border-radius: 8px; color: #e0e0e0; font-size: .9rem; outline: none; transition: border .2s; }
  input:focus { border-color: #2ecc71; }
  .row { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }
  .row3 { display: grid; grid-template-columns: 1fr 1fr 1fr; gap: 12px; }
  .btn { padding: 12px 24px; background: #2ecc71; color: #000; border: none; border-radius: 8px; font-size: .95rem; font-weight: 600; cursor: pointer; transition: opacity .2s; width: 100%; margin-top: 4px; }
  .btn:hover { opacity: .85; }
  .btn:disabled { opacity: .4; cursor: not-allowed; }
  .btn-dl { background: #9b59b6; color: #fff; text-decoration: none; display: block; text-align: center; padding: 12px; border-radius: 8px; font-weight: 600; font-size: .95rem; margin-top: 12px; }
  .btn-dl:hover { opacity: .85; }
  .result { margin-top: 28px; }
  .result-img { width: 100%; border-radius: 10px; border: 1px solid #222; }
  .badge { padding: 4px 10px; border-radius: 20px; font-size: .78rem; font-weight: 600; cursor: pointer; user-select: none; transition: all .15s; }
  .badge.high { background: #1a3a1a; color: #2ecc71; border: 1px solid #2ecc71; }
  .badge.med  { background: #3a2e00; color: #f1c40f; border: 1px solid #f1c40f; }
  .badge.low  { background: #3a1010; color: #e74c3c; border: 1px solid #e74c3c; }
  .badge.selected { outline: 2px solid #fff; opacity: 1; }
  .badge:not(.selected) { opacity: .65; }
  .badges { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 16px; }
  .word-table { width: 100%; border-collapse: collapse; margin-top: 12px; font-size: .85rem; }
  .word-table th { text-align: left; color: #555; font-size: .75rem; text-transform: uppercase; letter-spacing: 1px; padding: 6px 10px; border-bottom: 1px solid #222; }
  .word-table td { padding: 7px 10px; border-bottom: 1px solid #1a1a1a; color: #ddd; cursor: pointer; }
  .word-table tr:hover td { background: #1a1a1a; }
  .word-table tr.selected-row td { background: #1a2a1a; }
  .conf-pill { display: inline-block; padding: 2px 8px; border-radius: 10px; font-size: .75rem; font-weight: 600; }
  .conf-high { background: #1a3a1a; color: #2ecc71; }
  .conf-med  { background: #3a2e00; color: #f1c40f; }
  .conf-low  { background: #3a1010; color: #e74c3c; }
  .word-results { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 16px; }
  .word-tag { padding: 5px 12px; border-radius: 6px; font-size: .82rem; font-weight: 600; }
  .bypassed { background: #1a3a1a; color: #2ecc71; border: 1px solid #2ecc71; }
  .detected { background: #3a1010; color: #e74c3c; border: 1px solid #e74c3c; }
  .selection-bar { margin-top: 16px; background: #141414; border: 1px solid #2a2a2a; border-radius: 10px; padding: 14px 16px; display: none; }
  .selection-bar.visible { display: block; }
  .selection-label { font-size: .75rem; color: #555; text-transform: uppercase; letter-spacing: 1px; margin-bottom: 8px; }
  .selection-row { display: flex; align-items: center; gap: 10px; }
  .selection-text { flex: 1; background: #1a1a1a; border: 1px solid #333; border-radius: 6px; padding: 8px 12px; color: #e0e0e0; font-size: .88rem; font-family: monospace; word-break: break-all; }
  .copy-btn { padding: 8px 14px; background: #2a2a2a; border: 1px solid #444; border-radius: 6px; color: #ccc; font-size: .82rem; cursor: pointer; white-space: nowrap; transition: all .15s; }
  .copy-btn:hover { background: #333; color: #fff; border-color: #2ecc71; }
  .copy-btn.copied { background: #1e3a2f; border-color: #2ecc71; color: #2ecc71; }
  .section-title { font-size: .8rem; color: #555; text-transform: uppercase; letter-spacing: 1px; margin-bottom: 8px; }
  .video-info { background: #141420; border: 1px solid #2a2a40; border-radius: 8px; padding: 10px 14px; font-size: .82rem; color: #888; margin-bottom: 12px; }
  .video-info span { color: #9b59b6; font-weight: 600; }
  .spinner { display: none; text-align: center; padding: 20px; color: #2ecc71; font-size: .9rem; }
  .spinner.active { display: block; }
  .err { color: #e74c3c; font-size: .85rem; margin-top: 12px; }
  .video-opt { display: none; }
  .video-opt.visible { display: block; }
</style>
</head>
<body>
<div class="container">
  <h1>Text Detect / Crazy Clean</h1>
  <p class="subtitle">OCR detection &amp; pixel-level text bypasser — images &amp; videos</p>

  <div class="tabs">
    <div class="tab active" onclick="switchTab('detect')">Detect Text</div>
    <div class="tab" onclick="switchTab('crazy')">Crazy Clean</div>
  </div>

  <!-- DETECT PANEL -->
  <div class="panel active" id="panel-detect">
    <div class="drop-zone" id="dz-detect" ondragover="onDrag(event,'detect')" ondragleave="offDrag('detect')" ondrop="onDrop(event,'detect')">
      <input type="file" accept="image/*,video/*,.mp4,.mov,.avi,.mkv,.webm,.m4v" id="file-detect" onchange="onFile(event,'detect')">
      <div class="drop-icon" id="icon-detect">🖼️</div>
      <div class="drop-text">Drop image or video here or <span>browse</span></div>
      <div id="badge-type-detect"></div>
    </div>
    <div class="preview" id="preview-detect"></div>
    <div class="controls">
      <div class="video-opt" id="vopt-detect">
        <label>Sample rate (fps) — lower = faster, higher = more thorough</label>
        <input type="number" id="sample-fps" value="1" min="0.1" max="30" step="0.1">
      </div>
      <button class="btn" id="btn-detect" onclick="runDetect()" disabled>Run Detection</button>
    </div>
    <div class="spinner" id="spin-detect">Detecting text…</div>
    <div class="err" id="err-detect"></div>
    <div class="result" id="result-detect"></div>
  </div>

  <!-- CRAZY PANEL -->
  <div class="panel" id="panel-crazy">
    <div class="drop-zone" id="dz-crazy" ondragover="onDrag(event,'crazy')" ondragleave="offDrag('crazy')" ondrop="onDrop(event,'crazy')">
      <input type="file" accept="image/*,video/*,.mp4,.mov,.avi,.mkv,.webm,.m4v" id="file-crazy" onchange="onFile(event,'crazy')">
      <div class="drop-icon" id="icon-crazy">🧹</div>
      <div class="drop-text">Drop image or video here or <span>browse</span></div>
      <div id="badge-type-crazy"></div>
    </div>
    <div class="preview" id="preview-crazy"></div>
    <div class="controls">
      <div>
        <label>Target words (comma-separated)</label>
        <input type="text" id="words" placeholder='e.g. earn, money, Balance, "$529.67"'>
      </div>
      <div class="row">
        <div>
          <label>Passes</label>
          <input type="number" id="passes" value="2" min="1" max="10">
        </div>
        <div>
          <label>Padding (px)</label>
          <input type="number" id="padding" value="3" min="0" max="20">
        </div>
      </div>
      <div class="video-opt" id="vopt-crazy">
        <div style="background:#2a1a10;border:1px solid #5a3010;border-radius:8px;padding:10px 14px;font-size:.82rem;color:#e67e22;">
          ⚠️ Video mode processes every frame — can take a while for longer clips. Keep clips under ~30s for best results.
        </div>
      </div>
      <button class="btn" id="btn-crazy" onclick="runCrazy()" disabled>Run Crazy Clean</button>
    </div>
    <div class="spinner" id="spin-crazy">Cleaning… this may take a moment for video</div>
    <div class="err" id="err-crazy"></div>
    <div class="result" id="result-crazy"></div>
  </div>
</div>

<script>
const VIDEO_EXTS = ['mp4','mov','avi','mkv','webm','m4v'];
let files = { detect: null, crazy: null };
let fileTypes = { detect: 'image', crazy: 'image' };
let selectedWords = new Set();

function isVideo(f) {
  return VIDEO_EXTS.includes(f.name.split('.').pop().toLowerCase());
}

function switchTab(name) {
  document.querySelectorAll('.tab').forEach((t,i) => t.classList.toggle('active', ['detect','crazy'][i]===name));
  document.querySelectorAll('.panel').forEach(p => p.classList.remove('active'));
  document.getElementById('panel-'+name).classList.add('active');
}

function onDrag(e, name) { e.preventDefault(); document.getElementById('dz-'+name).classList.add('over'); }
function offDrag(name) { document.getElementById('dz-'+name).classList.remove('over'); }
function onDrop(e, name) { e.preventDefault(); offDrag(name); setFile(e.dataTransfer.files[0], name); }
function onFile(e, name) { setFile(e.target.files[0], name); }

function setFile(f, name) {
  if (!f) return;
  files[name] = f;
  const vid = isVideo(f);
  fileTypes[name] = vid ? 'video' : 'image';

  // icon + badge
  document.getElementById('icon-'+name).textContent = vid ? '🎬' : '🖼️';
  document.getElementById('badge-type-'+name).innerHTML =
    '<span class="file-type-badge '+(vid?'video':'image')+'">'+(vid?'VIDEO':'IMAGE')+' — '+f.name+'</span>';

  // preview
  const prev = document.getElementById('preview-'+name);
  if (vid) {
    const url = URL.createObjectURL(f);
    prev.innerHTML = '<video src="'+url+'" controls style="max-width:100%;border-radius:8px;margin-top:12px;"></video>';
  } else {
    const reader = new FileReader();
    reader.onload = ev => { prev.innerHTML = '<img src="'+ev.target.result+'" style="max-width:100%;border-radius:8px;margin-top:12px;">'; };
    reader.readAsDataURL(f);
  }

  // show/hide video-specific options
  const vopt = document.getElementById('vopt-'+name);
  if (vopt) vopt.classList.toggle('visible', vid);

  document.getElementById('btn-'+name).disabled = false;
  document.getElementById('result-'+name).innerHTML = '';
  document.getElementById('err-'+name).textContent = '';
  if (name === 'detect') selectedWords = new Set();
}

// ── detect ──────────────────────────────────────────────────────────────────
async function runDetect() {
  if (!files.detect) return;
  selectedWords = new Set();
  document.getElementById('btn-detect').disabled = true;
  document.getElementById('spin-detect').classList.add('active');
  document.getElementById('result-detect').innerHTML = '';
  document.getElementById('err-detect').textContent = '';

  const fd = new FormData();
  fd.append('image', files.detect);
  if (fileTypes.detect === 'video') {
    fd.append('sample_fps', document.getElementById('sample-fps').value);
  }

  try {
    const res  = await fetch('/api/detect', { method: 'POST', body: fd });
    const data = await res.json();
    if (data.error) throw new Error(data.error);

    let html = '';
    if (data.type === 'video') {
      html += '<div class="video-info">Sampled <span>'+data.frame_count+'</span> frames @ <span>'+data.sample_fps+' fps</span> — showing first frame annotation</div>';
    }
    html += '<p class="section-title">Annotated'+(data.type==='video'?' (first frame)':'')+'</p>';
    html += '<img class="result-img" src="data:image/jpeg;base64,'+data.image+'">';

    if (data.type === 'video') {
      // table view for video — more useful than badges
      html += '<p class="section-title" style="margin-top:16px;">Detected Words across frames ('+data.words.length+') — click row to select</p>';
      html += '<table class="word-table"><thead><tr><th>Word</th><th>Max Conf</th><th>Frame hits</th></tr></thead><tbody id="word-tbody">';
      data.words.forEach(w => {
        const cls = w.conf>70?'high':w.conf>40?'med':'low';
        const esc = w.text.replace(/"/g,'&quot;');
        html += '<tr onclick="toggleRow(this,\''+esc+'\')" data-word="'+esc+'">';
        html += '<td>'+w.text+'</td>';
        html += '<td><span class="conf-pill conf-'+cls+'">'+w.conf+'%</span></td>';
        html += '<td>'+w.frames+'</td>';
        html += '</tr>';
      });
      html += '</tbody></table>';
    } else {
      html += '<p class="section-title" style="margin-top:16px;">Detected Words ('+data.words.length+') — click to select</p>';
      html += '<div class="badges" id="badge-list">';
      data.words.forEach(w => {
        const cls = w.conf>70?'high':w.conf>40?'med':'low';
        const esc = w.text.replace(/"/g,'&quot;');
        html += '<span class="badge '+cls+'" data-word="'+esc+'" onclick="toggleBadge(this)">'+w.text+' <small>'+w.conf+'%</small></span>';
      });
      html += '</div>';
    }

    html += '<div class="selection-bar" id="selection-bar">';
    html += '<div class="selection-label">Selected words</div>';
    html += '<div class="selection-row"><div class="selection-text" id="selection-text"></div>';
    html += '<button class="copy-btn" id="copy-btn" onclick="copySelection()">Copy</button></div>';
    html += '</div>';

    document.getElementById('result-detect').innerHTML = html;
  } catch(e) {
    document.getElementById('err-detect').textContent = 'Error: '+e.message;
  } finally {
    document.getElementById('spin-detect').classList.remove('active');
    document.getElementById('btn-detect').disabled = false;
  }
}

function updateSelectionBar() {
  const bar = document.getElementById('selection-bar');
  const txt = document.getElementById('selection-text');
  if (!bar) return;
  if (selectedWords.size === 0) {
    bar.classList.remove('visible');
  } else {
    bar.classList.add('visible');
    txt.textContent = [...selectedWords].join(', ');
    const btn = document.getElementById('copy-btn');
    if (btn) { btn.textContent = 'Copy'; btn.classList.remove('copied'); }
  }
}

function toggleBadge(el) {
  const word = el.dataset.word;
  if (selectedWords.has(word)) { selectedWords.delete(word); el.classList.remove('selected'); }
  else { selectedWords.add(word); el.classList.add('selected'); }
  updateSelectionBar();
}

function toggleRow(tr, word) {
  if (selectedWords.has(word)) { selectedWords.delete(word); tr.classList.remove('selected-row'); }
  else { selectedWords.add(word); tr.classList.add('selected-row'); }
  updateSelectionBar();
}

function copySelection() {
  const txt = document.getElementById('selection-text').textContent;
  navigator.clipboard.writeText(txt).then(() => {
    const btn = document.getElementById('copy-btn');
    btn.textContent = 'Copied!'; btn.classList.add('copied');
    setTimeout(() => { btn.textContent = 'Copy'; btn.classList.remove('copied'); }, 1800);
  });
}

// ── crazy ────────────────────────────────────────────────────────────────────
async function runCrazy() {
  if (!files.crazy) return;
  const wordsRaw = document.getElementById('words').value.trim();
  if (!wordsRaw) { document.getElementById('err-crazy').textContent = 'Please enter target words.'; return; }
  document.getElementById('btn-crazy').disabled = true;
  document.getElementById('spin-crazy').classList.add('active');
  document.getElementById('result-crazy').innerHTML = '';
  document.getElementById('err-crazy').textContent = '';

  const fd = new FormData();
  fd.append('image', files.crazy);
  fd.append('words', wordsRaw);
  fd.append('passes', document.getElementById('passes').value);
  fd.append('padding', document.getElementById('padding').value);

  try {
    const res  = await fetch('/api/crazy', { method: 'POST', body: fd });
    const data = await res.json();
    if (data.error) throw new Error(data.error);

    let html = '';
    if (data.type === 'video') {
      html += '<p class="section-title">Processed Video</p>';
      html += '<a class="btn-dl" href="'+data.download_url+'" download="crazy_clean.mp4">⬇ Download cleaned video</a>';
    } else {
      html += '<p class="section-title">Cleaned Image</p>';
      html += '<img class="result-img" src="data:image/jpeg;base64,'+data.image+'">';
    }
    html += '<p class="section-title" style="margin-top:16px;">Word Status</p>';
    html += '<div class="word-results">';
    data.results.forEach(r => {
      html += '<span class="word-tag '+(r.bypassed?'bypassed':'detected')+'">'+(r.bypassed?'✓ BYPASSED':'✗ DETECTED')+': '+r.word+'</span>';
    });
    html += '</div>';
    document.getElementById('result-crazy').innerHTML = html;
  } catch(e) {
    document.getElementById('err-crazy').textContent = 'Error: '+e.message;
  } finally {
    document.getElementById('spin-crazy').classList.remove('active');
    document.getElementById('btn-crazy').disabled = false;
  }
}
</script>
</body>
</html>
"""

if __name__ == '__main__':
    print("Starting server at http://localhost:5001")
    app.run(debug=False, port=5001)
