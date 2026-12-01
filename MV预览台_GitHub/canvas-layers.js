(() => {
  "use strict";
  function text(context, value, x, y, size, color = "#ffffff") {
    if (!value) return;
    context.save();
    context.font = "700 " + size + 'px "Microsoft YaHei UI", "Segoe UI", sans-serif';
    context.textBaseline = "middle";
    context.textAlign = "center";
    context.lineJoin = "round";
    context.lineWidth = Math.max(2, size * 0.075);
    context.strokeStyle = "rgba(0, 0, 0, 0.88)";
    context.fillStyle = color;
    const lines = value.split("\n");
    lines.forEach((line, index) => {
      const baseline = y + (index - (lines.length - 1) / 2) * size * 1.18;
      context.strokeText(line, x, baseline);
      context.fillText(line, x, baseline);
    });
    context.restore();
  }

  function image(context, asset, x, y, width, height, fit = "contain") {
    const w = asset?.videoWidth || asset?.naturalWidth || asset?.width;
    const h = asset?.videoHeight || asset?.naturalHeight || asset?.height;
    if (!w || !h || (asset instanceof HTMLVideoElement && asset.readyState < 2)) return;
    const scale = (fit === "cover" ? Math.max : Math.min)(width / w, height / h);
    const renderWidth = w * scale;
    const renderHeight = h * scale;
    context.save();
    if (fit === "cover") {
      context.beginPath();
      context.rect(x - width / 2, y - height / 2, width, height);
      context.clip();
    }
    context.drawImage(asset, x - renderWidth / 2, y - renderHeight / 2, renderWidth, renderHeight);
    context.restore();
  }

  function loadImage(src) {
    const element = new Image();
    element.src = src;
    return element.decode().then(() => element);
  }

  window.CanvasLayers = {text, image, loadImage};
})();
