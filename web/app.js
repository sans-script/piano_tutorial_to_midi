(() => {
  const PITCHES = ["C", "D♭", "D", "E♭", "E", "F", "G♭", "G", "A♭", "A", "B♭", "B"];
  const PITCH_INDEX = Object.fromEntries(PITCHES.flatMap((name, index) => [
    [name, index], [name.replace("♭", "b"), index], [name.replace("♯", "#"), index],
  ]));
  const $ = (selector, root = document) => root.querySelector(selector);
  const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];

  const ui = {
    videoName: $("#videoName"),
    videoPlaceholder: $("#videoPlaceholder"),
    videoStage: $("#videoStage"),
    videoFrame: $("#videoFrame"),
    canvas: $("#overlay"),
    timeline: $("#timeline"),
    currentTime: $("#currentTime"),
    duration: $("#duration"),
    status: $(".status-line"),
    statusText: $("#statusText"),
    noteGrid: $("#noteGrid"),
    octaveSelect: $("#octaveSelect"),
    startNotePreview: $("#startNotePreview"),
    detectionResult: $("#detectionResult"),
    outputPath: $("#outputPath"),
    conversionResult: $("#conversionResult"),
    progressWrap: $("#progressWrap"),
  };

  let backend = null;
  let videoLoaded = false;
  let frameCount = 0;
  let fps = 30;
  let keyRects = [];
  let activeColor = "";
  let currentMode = "IDLE";
  let selectedPitch = null;
  let selectedMidiNote = null;
  let selectionStart = null;
  let selectionEnd = null;
  let isDragging = false;
  let pendingSelection = false;
  let outputSelected = false;
  let isConverting = false;
  let midiReady = false;
  let rangeStart = null;
  let rangeEnd = null;

  const stepsReady = [false, false, false, false, false];

  function setStatus(message, kind = "info") {
    ui.statusText.textContent = message;
    ui.status.dataset.kind = kind;
  }

  function formatTime(frame) {
    const seconds = fps > 0 ? frame / fps : 0;
    const minutes = Math.floor(seconds / 60);
    const wholeSeconds = Math.floor(seconds % 60);
    const fraction = Math.floor((seconds % 1) * 100);
    return `${String(minutes).padStart(2, "0")}:${String(wholeSeconds).padStart(2, "0")}.${String(fraction).padStart(2, "0")}`;
  }

  function updateTimeline(frame) {
    const max = Number(ui.timeline.max) || 1;
    frame = Math.min(frame, max);
    ui.timeline.style.setProperty("--pct", `${(frame / max) * 100}%`);
    ui.currentTime.textContent = formatTime(frame);
  }

  function updateRange() {
    const last = Math.max(1, frameCount - 1);
    const start = rangeStart ?? 0;
    const end = rangeEnd ?? last;
    const whole = rangeStart === null && rangeEnd === null;
    $("#rangeLabel").textContent = whole ? "Whole video" : `${formatTime(start)} – ${formatTime(end)}`;
    $("#rangeMark").classList.toggle("hidden", whole);
    $("#rangeMark").style.left = `${(start / last) * 100}%`;
    $("#rangeMark").style.width = `${((end - start) / last) * 100}%`;
    $("#clearRange").disabled = whole || isConverting;
    $("#setStart").disabled = !videoLoaded || isConverting;
    $("#setEnd").disabled = !videoLoaded || isConverting;
  }

  function setRangePoint(which) {
    const frame = Number(ui.timeline.value);
    if (which === "start") {
      rangeStart = frame;
      if (rangeEnd !== null && rangeEnd <= frame) rangeEnd = null;
    } else {
      rangeEnd = frame;
      if (rangeStart !== null && rangeStart >= frame) rangeStart = null;
    }
    updateRange();
  }

  function resizeCanvas() {
    const rect = ui.videoFrame.getBoundingClientRect();
    if (!rect.width || !rect.height) return;
    ui.canvas.width = Math.round(rect.width);
    ui.canvas.height = Math.round(rect.height);
    ui.canvas.style.width = `${rect.width}px`;
    ui.canvas.style.height = `${rect.height}px`;
    drawOverlay();
  }

  function drawOverlay() {
    const ctx = ui.canvas.getContext("2d");
    const width = ui.canvas.width;
    const height = ui.canvas.height;
    ctx.clearRect(0, 0, width, height);
    // Identified keys are painted by Python into the frame, like the live detection.
    if ((isDragging || pendingSelection) && selectionStart && selectionEnd) {
      const x = Math.min(selectionStart.x, selectionEnd.x) * width;
      const y = Math.min(selectionStart.y, selectionEnd.y) * height;
      const w = Math.abs(selectionEnd.x - selectionStart.x) * width;
      const h = Math.abs(selectionEnd.y - selectionStart.y) * height;
      ctx.fillStyle = "rgba(214,238,89,.12)";
      ctx.strokeStyle = "#d6ee59";
      ctx.lineWidth = 2;
      ctx.setLineDash([6, 4]);
      ctx.fillRect(x, y, w, h);
      ctx.strokeRect(x, y, w, h);
      ctx.setLineDash([]);
      if (pendingSelection) {
        ctx.fillStyle = "#d6ee59";
        ctx.font = "600 12px Consolas, monospace";
        ctx.fillText("ANALYZING…", x + 6, Math.max(14, y - 6));
      }
    }
  }

  function pointOnCanvas(event) {
    const rect = ui.canvas.getBoundingClientRect();
    return {
      x: Math.max(0, Math.min(1, (event.clientX - rect.left) / rect.width)),
      y: Math.max(0, Math.min(1, (event.clientY - rect.top) / rect.height)),
      px: event.clientX - rect.left,
      py: event.clientY - rect.top,
    };
  }

  function setMode(mode) {
    currentMode = mode;
    ui.videoStage.dataset.mode = mode;
    callBackend("set_mode", mode);
  }

  function callBackend(method, ...args) {
    if (!backend || typeof backend[method] !== "function") {
      setStatus("The Python WebView bridge is not ready yet.", "warning");
      return Promise.resolve(null);
    }
    try {
      const result = backend[method](...args);
      if (result && typeof result.catch === "function") {
        result.catch((error) => setStatus(`Python action failed: ${error.message || error}`, "error"));
      }
      return result;
    } catch (error) {
      setStatus(`Python action failed: ${error.message || error}`, "error");
      return Promise.resolve(null);
    }
  }

  function updateNavigation() {
    $$(".step-panel").forEach((panel) => panel.classList.toggle("complete", stepsReady[Number(panel.dataset.step)]));
    $("#convertButton").disabled = !outputSelected || !stepsReady[1] || !stepsReady[2] || !stepsReady[3] || isConverting;
    $("#convertButton").classList.toggle("hidden", isConverting);
    $("#cancelButton").classList.toggle("hidden", !isConverting);
    updateRange();
  }

  function goToStep(step) {
    const panel = $(`.step-panel[data-step="${step}"]`);
    if (panel) panel.scrollIntoView({ behavior: "smooth", block: "start" });
  }

  function createNoteSelector() {
    PITCHES.forEach((name, pitch) => {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "note-button";
      button.textContent = name;
      button.setAttribute("aria-label", name.replace("♭", " flat"));
      button.dataset.pitch = String(pitch);
      button.addEventListener("click", () => selectPitch(pitch));
      ui.noteGrid.append(button);
    });
    for (let octave = -1; octave <= 8; octave += 1) {
      const option = document.createElement("option");
      option.value = String(octave);
      option.textContent = `Octave ${octave}`;
      if (octave === 2) option.selected = true;
      ui.octaveSelect.append(option);
    }
    ui.octaveSelect.addEventListener("change", updateStartNote);
  }

  function selectPitch(pitch) {
    selectedPitch = pitch;
    $$(".note-button").forEach((button) => button.classList.toggle("active", Number(button.dataset.pitch) === pitch));
    updateStartNote();
  }

  function updateStartNote() {
    if (selectedPitch === null) return;
    const octave = Number(ui.octaveSelect.value);
    selectedMidiNote = (octave + 1) * 12 + selectedPitch;
    const noteName = `${PITCHES[selectedPitch]}${octave}`;
    ui.startNotePreview.textContent = noteName;
    callBackend("set_start_note", String(selectedMidiNote));
    stepsReady[2] = true;
    updateNavigation();
  }

  function chooseDetectedPitch(noteName) {
    if (!noteName) return;
    const pitch = PITCH_INDEX[noteName];
    if (pitch === undefined) return;
    selectPitch(pitch);
  }

  function activateColorButton(button) {
    activeColor = button.dataset.color;
    $$(".color-sample").forEach((item) => item.classList.toggle("active", item === button));
    setMode("COLOR_PICK");
  }

  function listenBackend(name, handler) {
    window.addEventListener(`backend:${name}`, (event) => handler(event.detail));
  }

  function initializeBackend() {
    if (!window.pywebview || !window.pywebview.api) {
      setStatus("The Python WebView bridge could not start. Restart the app.", "error");
      return;
    }
    backend = window.pywebview.api;
    listenBackend("stateChanged", ({ message, kind }) => setStatus(message, kind));
    listenBackend("videoReady", ({ name, frames, fps: frameRate }) => {
        videoLoaded = true;
        frameCount = frames;
        fps = frameRate || 30;
        stepsReady.splice(1, 4, false, false, false, false);
        keyRects = [];
        selectedPitch = null;
        selectedMidiNote = null;
        outputSelected = false;
        midiReady = false;
        rangeStart = null;
        rangeEnd = null;
        $("#scoreActions").classList.add("hidden");
        ui.progressWrap.classList.add("hidden");
        $$(".note-button").forEach((button) => button.classList.remove("active"));
        $$(".color-sample").forEach((button) => {
          button.classList.remove("active", "sampled");
          button.querySelector(".swatch").removeAttribute("style");
          button.querySelector(".sample-check").textContent = "—";
        });
        ui.startNotePreview.textContent = "—";
        ui.detectionResult.classList.add("hidden");
        ui.outputPath.classList.add("hidden");
        ui.conversionResult.classList.add("hidden");
        $("#playMidi").disabled = true;
        $("#stopMidi").disabled = true;
        ui.videoName.textContent = name;
        ui.timeline.max = String(Math.max(0, frames - 1));
        ui.timeline.disabled = false;
        ui.duration.textContent = formatTime(Math.max(0, frames - 1));
        updateTimeline(0);
        stepsReady[0] = true;
        updateNavigation();
    });
    listenBackend("frameReady", ({ data, frame, width, height }) => {
        ui.videoFrame.src = data;
        ui.videoFrame.onload = () => {
          ui.videoPlaceholder.classList.add("hidden");
          ui.videoStage.classList.remove("hidden");
          resizeCanvas();
        };
        ui.timeline.value = String(frame);
        updateTimeline(frame);
        ui.videoFrame.dataset.sourceWidth = String(width);
        ui.videoFrame.dataset.sourceHeight = String(height);
        if (width && height) ui.videoStage.style.setProperty("--ar", width / height);
    });
    listenBackend("selectionReady", ({ rectangles, detectedNote, feedback }) => {
        pendingSelection = false;
        keyRects = rectangles;
        const details = feedback;
        ui.detectionResult.textContent = details.message;
        ui.detectionResult.classList.remove("hidden");
        ui.detectionResult.dataset.kind = details.success ? "success" : "warning";
        stepsReady[1] = keyRects.length > 0;
        drawOverlay();
        if (detectedNote) chooseDetectedPitch(detectedNote);
        updateNavigation();
        if (stepsReady[1]) goToStep(2);
    });
    listenBackend("colorReady", ({ key: keyName, color }) => {
        const button = $(`.color-sample[data-color="${keyName}"]`);
        if (!button) return;
        button.classList.add("sampled");
        button.classList.remove("active");
        button.querySelector(".swatch").style.backgroundColor = color;
        button.querySelector(".swatch").style.borderColor = color;
        button.querySelector(".sample-check").textContent = color.toUpperCase();
        const allSampled = $$(".color-sample").every((item) => item.classList.contains("sampled"));
        stepsReady[3] = allSampled;
        if (allSampled) goToStep(4);
        activeColor = "";
        setMode("IDLE");
        updateNavigation();
    });
    listenBackend("destinationReady", ({ path }) => {
        outputSelected = true;
        ui.outputPath.textContent = path;
        ui.outputPath.classList.remove("hidden");
        updateNavigation();
    });
    listenBackend("progressUpdated", ({ frame, done, total, left, right, preview }) => {
        ui.progressWrap.classList.remove("hidden");
        const percent = Math.min(100, Math.round((done / Math.max(total, 1)) * 100));
        $("#progressFill").style.width = `${percent}%`;
        $("#progressPercent").textContent = `${percent}%`;
        $("#progressLabel").textContent = `Frame ${done.toLocaleString()} / ${total.toLocaleString()}`;
        $("#noteCounts").textContent = `${left + right} notes (left ${left}, right ${right})`;
        if (preview) {
          ui.timeline.value = String(frame);
          updateTimeline(frame);
          ui.videoFrame.src = preview;
          ui.videoFrame.onload = resizeCanvas;
        }
    });
    listenBackend("conversionFinished", ({ success, message, path, bpm }) => {
        isConverting = false;
        midiReady = success;
        if (success) $("#bpmInput").placeholder = `Auto ${bpm}`;
        ui.conversionResult.textContent = message;
        ui.conversionResult.dataset.kind = success ? "success" : "error";
        ui.conversionResult.classList.remove("hidden");
        $("#playMidi").disabled = !success;
        $("#scoreActions").classList.toggle("hidden", !success);
        ui.progressWrap.classList.add("hidden");
        stepsReady[4] = success;
        updateNavigation();
    });
    listenBackend("playbackFinished", ({ message }) => {
        $("#playMidi").disabled = !midiReady;
        $("#stopMidi").disabled = true;
        setStatus(message, "info");
    });
    callBackend("get_initial_state").then((state) => {
      if (state) setStatus(state.message, state.kind || "info");
    });
  }

  $("#openVideo").addEventListener("click", () => callBackend("open_video"));
  $("#openVideoCard").addEventListener("click", () => callBackend("open_video"));
  $("#chooseOutput").addEventListener("click", () => callBackend("choose_destination"));
  $("#convertButton").addEventListener("click", () => {
    isConverting = true;
    midiReady = false;
    $("#convertButton").disabled = true;
    ui.conversionResult.classList.add("hidden");
    $("#progressWrap").classList.remove("hidden");
    $("#progressFill").style.width = "0%";
    $("#progressPercent").textContent = "0%";
    callBackend("convert", $("#meterSelect").value, $("#livePreview").checked,
      rangeStart ?? 0, rangeEnd === null ? null : rangeEnd + 1, $("#bpmInput").value || null);
    updateNavigation();
  });
  $("#playMidi").addEventListener("click", () => {
    $("#playMidi").disabled = true;
    $("#stopMidi").disabled = false;
    callBackend("play_midi");
  });
  $("#stopMidi").addEventListener("click", () => callBackend("stop_midi"));
  $("#cancelButton").addEventListener("click", () => callBackend("cancel_conversion"));
  $("#setStart").addEventListener("click", () => setRangePoint("start"));
  $("#setEnd").addEventListener("click", () => setRangePoint("end"));
  $("#clearRange").addEventListener("click", () => { rangeStart = null; rangeEnd = null; updateRange(); });
  $("#urlForm").addEventListener("submit", (event) => {
    event.preventDefault();
    const url = $("#urlInput").value.trim();
    if (url) callBackend("open_url", url);
  });
  $$(".color-sample").forEach((button) => button.addEventListener("click", () => activateColorButton(button)));
  ui.timeline.addEventListener("input", () => updateTimeline(Number(ui.timeline.value)));
  ui.timeline.addEventListener("change", () => callBackend("seek_frame", Number(ui.timeline.value)));

  ui.canvas.addEventListener("pointerdown", (event) => {
    if (currentMode === "COLOR_PICK" || pendingSelection) return;
    selectionStart = pointOnCanvas(event);
    keyRects = [];
    selectionEnd = selectionStart;
    isDragging = true;
    ui.canvas.setPointerCapture(event.pointerId);
    drawOverlay();
  });
  ui.canvas.addEventListener("pointermove", (event) => {
    if (!isDragging) return;
    selectionEnd = pointOnCanvas(event);
    drawOverlay();
  });
  ui.canvas.addEventListener("pointerup", (event) => {
    if (isDragging && selectionStart && selectionEnd) {
      selectionEnd = pointOnCanvas(event);
      isDragging = false;
      const start = selectionStart;
      const end = selectionEnd;
      if (Math.abs(start.x - end.x) > .015 && Math.abs(start.y - end.y) > .015) {
        pendingSelection = true;
        drawOverlay();
        setStatus("Finding keys…", "info");
        Promise.resolve(callBackend("analyze_selection", start.x, start.y, end.x, end.y)).finally(() => {
          if (pendingSelection) { pendingSelection = false; drawOverlay(); }
        });
      } else {
        setStatus("Drag a box from the top of the black keys to the bottom of the white keys.", "warning");
      }
      setMode("IDLE");
    } else if (currentMode === "COLOR_PICK" && activeColor) {
      const point = pointOnCanvas(event);
      callBackend("sample_color", activeColor, point.x, point.y);
    }
  });
  window.addEventListener("resize", resizeCanvas);
  ui.videoFrame.addEventListener("load", resizeCanvas);

  window.addEventListener("pywebviewready", initializeBackend);
  createNoteSelector();
  updateNavigation();
  if (window.pywebview && window.pywebview.api) initializeBackend();
})();
