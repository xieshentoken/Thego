/* Camera and renderer shared by the STEP and parametric previews. */
const Preview3D = (() => {
  const distance = 3.2;
  const multiply = ([ax, ay, az, aw], [bx, by, bz, bw]) => [
    aw * bx + ax * bw + ay * bz - az * by,
    aw * by - ax * bz + ay * bw + az * bx,
    aw * bz + ax * by - ay * bx + az * bw,
    aw * bw - ax * bx - ay * by - az * bz,
  ];
  function rotation(x, y, z, angle) {
    const s = Math.sin(angle / 2);
    return [x * s, y * s, z * s, Math.cos(angle / 2)];
  }

  class Camera {
    constructor() { this.reset(); }
    reset() {
      this.orientation = multiply(rotation(1, 0, 0, 0.60 - Math.PI / 2), rotation(0, 0, 1, -0.58));
      this.zoom = 1;
      this.panOffset = [0, 0];
      this.setProjection("perspective");
    }
    pan(dx, dy) {
      this.panOffset[0] += dx;
      this.panOffset[1] += dy;
    }
    setView(view) {
      const front = rotation(1, 0, 0, -Math.PI / 2);
      this.orientation = {
        top: [0, 0, 0, 1],
        bottom: [1, 0, 0, 0], // Half turn about X. Look from −Z with +X still to the right.
        front,
        side: multiply(front, rotation(0, 0, 1, -Math.PI / 2)),
      }[view];
      this.panOffset = [0, 0];
      this.setProjection("orthographic");
    }
    setProjection(projection) {
      this.orthographic = projection === "orthographic";
    }
    orbit(dx, dy, span, roll = false) {
      const movement = roll ? Math.abs(dx) : Math.hypot(dx, dy);
      if (!movement) return;
      const angle = movement * 2 * Math.PI / Math.max(1, span);
      const change = roll ? rotation(0, 0, -Math.sign(dx), angle)
        : rotation(dy / movement, dx / movement, 0, angle);
      const q = multiply(change, this.orientation);
      const length = Math.hypot(...q);
      this.orientation = q.map(value => value / length);
    }
    matrix() {
      const [x, y, z, w] = this.orientation;
      return [
        1 - 2 * (y*y + z*z), 2 * (x*y + z*w), 2 * (x*z - y*w),
        2 * (x*y - z*w), 1 - 2 * (x*x + z*z), 2 * (y*z + x*w),
        2 * (x*z + y*w), 2 * (y*z - x*w), 1 - 2 * (x*x + y*y),
      ];
    }
  }

  const rotate = (p, m) => [0, 1, 2].map(i => p[0] * m[i] + p[1] * m[i + 3] + p[2] * m[i + 6]);
  function project(point, scene, matrix, focal, width, height, camera) {
    const [x, y, z] = rotate(point.map((value, i) => (value - scene.center[i]) / scene.radius), matrix);
    const depth = distance - z;
    const scale = focal / (camera?.orthographic ? distance : depth);
    const [dx, dy] = camera?.panOffset ?? [0, 0];
    return [width / 2 + x * scale + dx, height / 2 - 11 - y * scale + dy, depth];
  }

  function program(gl) {
    const vertex = `
      attribute vec3 aPosition;
      attribute vec3 aNormal;
      attribute vec4 aColor;
      uniform mat3 uRotation;
      uniform vec3 uCenter;
      uniform float uRadius;
      uniform vec2 uScale;
      uniform vec2 uOffset;
      uniform bool uOrthographic;
      uniform bool uLit;
      varying mediump vec4 vColor;
      void main() {
        vec3 p = uRotation * ((aPosition - uCenter) / uRadius);
        float depth = ${distance.toFixed(1)} - p.z;
        float projectionDepth = uOrthographic ? ${distance.toFixed(1)} : depth;
        float clipDepth = uOrthographic ? -p.z : (8.25 * depth - 4.0) / 7.75;
        gl_Position = vec4(p.xy * uScale + uOffset * projectionDepth, clipDepth, projectionDepth);
        vec3 light = normalize(vec3(-0.42, 0.72, 0.55));
        float tint = uLit ? 0.65 + 0.35 * abs(dot(uRotation * aNormal, light)) : 1.0;
        vColor = vec4(aColor.rgb * tint, aColor.a);
      }`;
    const fragment = `precision mediump float;
      varying mediump vec4 vColor;
      void main() { gl_FragColor = vColor; }`;
    const result = gl.createProgram();
    for (const [type, source] of [[gl.VERTEX_SHADER, vertex], [gl.FRAGMENT_SHADER, fragment]]) {
      const shader = gl.createShader(type);
      gl.shaderSource(shader, source);
      gl.compileShader(shader);
      if (!gl.getShaderParameter(shader, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(shader));
      gl.attachShader(result, shader);
      gl.deleteShader(shader);
    }
    gl.linkProgram(result);
    if (!gl.getProgramParameter(result, gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(result));
    return result;
  }

  class Renderer {
    constructor(canvas) {
      this.canvas = canvas;
      this.gl = canvas.getContext("webgl", { antialias: true });
      if (!this.gl) return;
      const gl = this.gl;
      this.program = program(gl);
      const uniforms = ["uRotation", "uCenter", "uRadius", "uScale", "uOffset", "uOrthographic", "uLit"];
      this.uniform = Object.fromEntries(uniforms.map(name => [name, gl.getUniformLocation(this.program, name)]));
      const attributes = ["aPosition", "aNormal", "aColor"];
      this.attributes = attributes.map(name => gl.getAttribLocation(this.program, name));
      for (const loc of this.attributes) gl.enableVertexAttribArray(loc);
      this.buffers = Array.from({ length: 5 }, () => gl.createBuffer());
      gl.enable(gl.DEPTH_TEST);
      gl.blendFuncSeparate(gl.SRC_ALPHA, gl.ONE_MINUS_SRC_ALPHA, gl.ONE, gl.ONE_MINUS_SRC_ALPHA);
    }
    setScene(faces, edges, bounds, color, edgeColor, flow = []) {
      this.center = bounds.lo.map((v, i) => (v + bounds.hi[i]) / 2);
      this.radius = Math.hypot(...bounds.hi.map((v, i) => v - bounds.lo[i])) / 2 || 1;
      this.edges = edges;
      this.edgeColor = edgeColor;
      this.flow = flow;
      const prepared = faces.map(face => ({ ...face, color: color(face) }));
      if (!this.gl) { this.faces = prepared; return; }
      const opaque = [], ghosted = [], highlighted = [];
      const pack = (target, p, n, c) => target.push(...p, ...n, ...c);
      for (const face of prepared) {
        const buffer = face.highlighted ? highlighted : face.color[3] < 1 ? ghosted : opaque;
        for (let i = 1; i < face.p.length - 1; i++) {
          for (const point of [face.p[0], face.p[i], face.p[i + 1]]) pack(buffer, point, face.n, face.color);
        }
      }
      const lines = [];
      for (const edge of edges) for (const point of edge) pack(lines, point, [0, 0, 0], edgeColor);
      const streamlines = [];
      for (const [a, b, tint] of flow) {
        pack(streamlines, a, [0, 0, 0], tint);
        pack(streamlines, b, [0, 0, 0], tint);
      }
      this.counts = [opaque, lines, ghosted, highlighted, streamlines].map((vertices, index) => {
        const gl = this.gl;
        gl.bindBuffer(gl.ARRAY_BUFFER, this.buffers[index]);
        gl.bufferData(gl.ARRAY_BUFFER, new Float32Array(vertices), gl.STATIC_DRAW);
        return vertices.length / 10;
      });
    }
    pick(faces, camera, width, height, x, y) {
      // Reuse the render projection, then depth-test barycentric hits in screen space.
      const matrix = camera.matrix(), focal = Math.min(width, height - 44) * 1.425 * camera.zoom;
      const cache = new Map();
      function point(p, scene) {
        if (!cache.has(p)) cache.set(p, project(p, scene, matrix, focal, width, height, camera));
        return cache.get(p);
      }
      let nearest = Infinity, entity;
      for (const face of faces) {
        const [a,b,c] = face.p.map(p => point(p, this));
        const area = (b[1]-c[1])*(a[0]-c[0]) + (c[0]-b[0])*(a[1]-c[1]);
        if (Math.abs(area) < 1e-9) continue;
        const u = ((b[1]-c[1])*(x-c[0]) + (c[0]-b[0])*(y-c[1]))/area;
        const v = ((c[1]-a[1])*(x-c[0]) + (a[0]-c[0])*(y-c[1]))/area;
        const w = 1-u-v;
        if (Math.min(u,v,w) < -1e-8) continue;
        const depth = camera.orthographic ? u*a[2]+v*b[2]+w*c[2] : 1/(u/a[2]+v/b[2]+w/c[2]);
        if (depth < nearest) { nearest = depth; entity = face.entity; }
      }
      return entity;
    }
    draw(camera, width, height, outline) {
      if (!(width > 0 && height > 44)) return;
      const dpr = devicePixelRatio || 1, cv = this.canvas;
      const w = Math.round(width * dpr), h = Math.round(height * dpr);
      if (cv.width !== w || cv.height !== h) { cv.width = w; cv.height = h; }
      const focal = Math.min(width, height - 44) * 1.425 * camera.zoom;
      const matrix = camera.matrix();
      if (this.gl) this.drawGL(matrix, focal, width, height, outline, camera);
      else this.drawCanvas(matrix, focal, width, height, dpr, outline, camera);
    }
    drawGL(matrix, focal, width, height, outline, camera) {
      const gl = this.gl, u = this.uniform;
      gl.viewport(0, 0, this.canvas.width, this.canvas.height);
      gl.depthMask(true);
      gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
      if (!this.counts) return;
      gl.useProgram(this.program);
      gl.uniformMatrix3fv(u.uRotation, false, matrix);
      gl.uniform3fv(u.uCenter, this.center);
      gl.uniform1f(u.uRadius, this.radius);
      gl.uniform2f(u.uScale, 2 * focal / width, 2 * focal / height);
      const [dx, dy] = camera.panOffset;
      gl.uniform2f(u.uOffset, 2 * dx / width, (22 - 2 * dy) / height);
      gl.uniform1i(u.uOrthographic, camera.orthographic);
      const draw = (index, mode, lit) => {
        if (!this.counts[index]) return;
        gl.uniform1i(u.uLit, lit);
        gl.bindBuffer(gl.ARRAY_BUFFER, this.buffers[index]);
        this.attributes.forEach((loc, i) => gl.vertexAttribPointer(loc, i === 2 ? 4 : 3, gl.FLOAT, false, 40, i * 12));
        gl.drawArrays(mode, 0, this.counts[index]);
      };
      gl.disable(gl.BLEND);
      draw(0, gl.TRIANGLES, 1);
      gl.enable(gl.BLEND);
      gl.depthMask(false);
      const hasHighlight = this.counts[3] > 0;
      if (outline && !hasHighlight) draw(1, gl.LINES, 0);
      draw(2, gl.TRIANGLES, 1);
      if (hasHighlight) {
        // Ghosted assembly faces do not write depth, so the active part stays visible inside them.
        gl.depthMask(true);
        draw(3, gl.TRIANGLES, 1);
        gl.depthMask(false);
        if (outline) draw(1, gl.LINES, 0);
      }
      draw(4, gl.LINES, 0);
    }
    drawCanvas(matrix, focal, width, height, dpr, outline, camera) {
      const ctx = this.canvas.getContext("2d");
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.clearRect(0, 0, width, height);
      if (!this.faces) return;
      const projections = new Map();
      const location = point => {
        if (!projections.has(point)) projections.set(point, project(point, this, matrix, focal, width, height, camera));
        return projections.get(point);
      };
      const path = pts => {
        ctx.beginPath();
        for (const [i, [x, y]] of pts.entries()) i ? ctx.lineTo(x, y) : ctx.moveTo(x, y);
      };
      const light = [-0.42, 0.72, 0.55], length = Math.hypot(...light);
      const list = this.faces.map(face => {
        const pts = face.p.map(location);
        const n = rotate(face.n, matrix);
        const shade = 0.65 + 0.35 * Math.abs(n.reduce((s, v, i) => s + v * light[i], 0)) / length;
        return { pts, depth: pts.reduce((sum, point) => sum + point[2], 0) / pts.length,
          color: face.color.slice(0, 3).map(v => Math.round(v * 255 * shade)), alpha: face.color[3],
          highlighted: Number(Boolean(face.highlighted)) };
      });
      list.sort((a, b) => a.highlighted - b.highlighted || b.depth - a.depth);
      for (const { pts, color, alpha } of list) {
        path(pts);
        ctx.closePath();
        ctx.fillStyle = `rgba(${color.join(",")},${alpha})`;
        ctx.fill();
      }
      if (outline) {
        const color = this.edgeColor.slice(0, 3).map(v => Math.round(v * 255));
        ctx.strokeStyle = `rgba(${color.join(",")},${this.edgeColor[3]})`;
        ctx.beginPath();
        for (const [a, b] of this.edges) { ctx.moveTo(...location(a).slice(0, 2)); ctx.lineTo(...location(b).slice(0, 2)); }
        ctx.stroke();
      }
      for (const [a, b, color] of this.flow) {
        ctx.strokeStyle = `rgb(${color.slice(0, 3).map(v => Math.round(v * 255)).join(",")})`;
        ctx.lineWidth = 1.35;
        path([location(a), location(b)]);
        ctx.stroke();
      }
    }
  }

  function drawAxes(canvas, matrix, color) {
    const dpr = devicePixelRatio || 1;
    canvas.width = 60 * dpr;
    canvas.height = 60 * dpr;
    const ctx = canvas.getContext("2d");
    ctx.scale(dpr, dpr);
    ctx.fillStyle = ctx.strokeStyle = color;
    ctx.font = "10px monospace";
    for (const [i, label] of ["x", "y", "z"].entries()) {
      const x = 29 + matrix[i * 3] * 17, y = 29 - matrix[i * 3 + 1] * 17;
      ctx.beginPath(); ctx.moveTo(29, 29); ctx.lineTo(x, y); ctx.stroke();
      ctx.fillText(label, x + 2, y + 3);
    }
  }

  return { Camera, Renderer, drawAxes, project };
})();
