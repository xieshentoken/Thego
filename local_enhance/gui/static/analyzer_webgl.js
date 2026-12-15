/* A single private WebGL2 surface serves every visible pane. The live canvases
   stay 2D so a lost context can fall back without replacing a pointer target. */
"use strict";
const AnalyzerWebGL=(()=>{
  const vertex=`#version 300 es
    layout(location=0) in vec4 samplePoint;
    uniform mat3 rotation;
    uniform vec2 scale, pan;
    uniform bool perspective;
    out highp float field;
    void main(){
      // Coordinates are relative to the common orbit centre in eye distances.
      // The camera is at least 3.2 bounding radii away.
      vec3 p=rotation*samplePoint.xyz;
      float w=perspective?1.0-p.z:1.0;
      gl_Position=vec4(p.xy*scale+pan*w,-p.z,w);
      field=samplePoint.w;
    }`;
  const fragment=`#version 300 es
    precision highp float;
    in highp float field;
    uniform highp sampler2D ramp;
    out vec4 colour;
    void main(){
      int i=int(floor(clamp(field,0.0,1.0)*1023.0+0.5));
      colour=texelFetch(ramp,ivec2(i,0),0);
    }`;
  const budget=128*1024*1024;
  function unsupported(views,options){
    if(options.slice)return "Slice";
    if(options.opacity!==1)return "Opacity";
    if(options.edges)return "Mesh edges";
    if(options.keepArrows&&options.arrows)return "Live arrows";
    let bytes=0;
    for(const {series} of views)for(const {plot} of series){
      if(!plot.triangles?.packed||!plot.triangles.length||!(plot.points||plot.xyz).packed||
        (plot.samples&&!plot.samples.packed)||(options.deform&&plot.displacement&&!plot.displacement.packed))
        return "Unpacked geometry";
      bytes+=plot.triangles.length*3*16;
    }
    return bytes>budget?"Surface buffer limit":"";
  }
  // Expand corners once, as a shared vertex can belong to two different
  // finite elements. Subtract origin and colour offset before Float32 conversion.
  function corners(plot,box,range,distance,deform){
    const faces=plot.triangles.packed,indices=plot.samples?.packed||faces;
    const points=(plot.points||plot.xyz).packed,delta=deform&&plot.displacement?.packed;
    const out=new Float32Array(4*faces.length),span=range.high-range.low;
    for(let j=0;j<faces.length;j++){
      const i=3*faces[j],k=4*j;
      for(let d=0;d<3;d++){
        const x=points[i+d]+(delta?deform*delta[i+d]:0);
        out[k+d]=(x-box.center[d])/distance;
      }
      out[k+3]=span?(plot.values[indices[j]]-range.low)/span:511/1023;
      if(!Number.isFinite(out[k]+out[k+1]+out[k+2]+out[k+3]))throw Error("Invalid surface data or colour range");
    }
    return out;
  }
  function initialise(gl){
    const program=gl.createProgram();
    if(!program)throw Error("Cannot allocate WebGL program");
    try{
      for(const [kind,source] of [[gl.VERTEX_SHADER,vertex],[gl.FRAGMENT_SHADER,fragment]]){
        const shader=gl.createShader(kind);
        if(!shader)throw Error("Cannot allocate shader");
        try{
          gl.shaderSource(shader,source);gl.compileShader(shader);
          if(!gl.getShaderParameter(shader,gl.COMPILE_STATUS))throw Error(gl.getShaderInfoLog(shader));
          gl.attachShader(program,shader);
        }finally{gl.deleteShader(shader);}
      }
      gl.linkProgram(program);
      if(!gl.getProgramParameter(program,gl.LINK_STATUS))throw Error(gl.getProgramInfoLog(program));
      gl.useProgram(program);
      const texture=gl.createTexture();
      if(!texture)throw Error("Cannot allocate colour texture");
      gl.bindTexture(gl.TEXTURE_2D,texture);
      gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_MIN_FILTER,gl.NEAREST);
      gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_MAG_FILTER,gl.NEAREST);
      gl.texStorage2D(gl.TEXTURE_2D,1,gl.RGB8,1024,1);
      gl.enable(gl.DEPTH_TEST);gl.disable(gl.DITHER);
      gl.enableVertexAttribArray(0);
      const uniform=name=>gl.getUniformLocation(program,name);
      gl.uniform1i(uniform("ramp"),0);
      return {program,texture,rotation:uniform("rotation"),scale:uniform("scale"),
        pan:uniform("pan"),perspective:uniform("perspective")};
    }catch(error){gl.deleteProgram(program);throw error;}
  }
  function create(redraw,makeCanvas=()=>document.createElement("canvas")){
    let canvas,gl,gpu,blocked="",lost=false;
    const buffers=new Map();
    function clear(){
      for(const entry of buffers.values())gl.deleteBuffer(entry.buffer);
      buffers.clear();
    }
    function dispose(){
      clear();
      if(gpu){gl.deleteTexture(gpu.texture);gl.deleteProgram(gpu.program);gpu=null;}
    }
    function failure(error){
      dispose();
      blocked=error.message||"WebGL error";
      console.warn("Analyzer navigation switched to CPU",error);
      return false;
    }
    function prepare(views,options){
      if(lost||blocked)return false;
      try{
        if(!canvas){
          canvas=makeCanvas();
          canvas.addEventListener("webglcontextlost",event=>{
            event.preventDefault();lost=true;gpu=null;buffers.clear();redraw();
          });
          canvas.addEventListener("webglcontextrestored",()=>{lost=false;blocked="";redraw();});
          gl=canvas.getContext("webgl2",{alpha:true,depth:true,antialias:false,failIfMajorPerformanceCaveat:true});
          if(!gl){blocked="WebGL 2 unavailable";return false;}
        }
        if(gl.isContextLost())return false;
        if(!gpu)gpu=initialise(gl);
        const wanted=new Map();
        for(const {series,box,range} of views){
          const distance=AnalyzerPlot.eyeDistance(box,options.deform);
          const key=[...box.center,distance,options.deform,range.low,range.high].join(",");
          for(const {plot} of series){
            if(wanted.has(plot)&&wanted.get(plot).key!==key)return false;
            wanted.set(plot,{key,box,range,distance});
          }
        }
        for(const [plot,entry] of buffers)if(wanted.get(plot)?.key!==entry.key){
          gl.deleteBuffer(entry.buffer);buffers.delete(plot);
        }
        for(const [plot,{key,box,range,distance}] of wanted){
          if(buffers.has(plot))continue;
          const data=corners(plot,box,range,distance,options.deform);
          const buffer=gl.createBuffer();
          if(!buffer)throw Error("WebGL surface allocation failed");
          buffers.set(plot,{key,buffer,count:data.length/4});
          gl.bindBuffer(gl.ARRAY_BUFFER,buffer);
          gl.bufferData(gl.ARRAY_BUFFER,data,gl.STATIC_DRAW);
          const error=gl.getError();
          if(error!==gl.NO_ERROR)throw Error("WebGL surface upload failed ("+error+")");
        }
        return true;
      }catch(error){return failure(error);}
    }
    function draw(ctx,view,camera,proj,w,h,dpr){
      if(!gpu||lost||gl.isContextLost())return false;
      try{
        if(canvas.width!==w)canvas.width=w;
        if(canvas.height!==h)canvas.height=h;
        if(gl.drawingBufferWidth!==w||gl.drawingBufferHeight!==h)throw Error("WebGL viewport unavailable");
        gl.viewport(0,0,w,h);
        gl.clear(gl.COLOR_BUFFER_BIT|gl.DEPTH_BUFFER_BIT);
        gl.uniformMatrix3fv(gpu.rotation,false,proj.m);
        const scale=2*proj.scale*proj.distance;
        gl.uniform2f(gpu.scale,scale/w,scale/h);
        gl.uniform2f(gpu.pan,2*dpr*camera.panOffset[0]/w,-2*dpr*camera.panOffset[1]/h);
        gl.uniform1i(gpu.perspective,proj.perspective?1:0);
        gl.texSubImage2D(gl.TEXTURE_2D,0,0,0,1024,1,gl.RGB,gl.UNSIGNED_BYTE,view.range.ramp);
        for(const {plot} of view.series){
          const {buffer,count}=buffers.get(plot);
          gl.bindBuffer(gl.ARRAY_BUFFER,buffer);
          gl.vertexAttribPointer(0,4,gl.FLOAT,false,0,0);
          gl.drawArrays(gl.TRIANGLES,0,count);
        }
        if(gl.isContextLost())return false;
        ctx.clearRect(0,0,w,h);
        ctx.drawImage(canvas,0,0);
        return true;
      }catch(error){return failure(error);}
    }
    return {prepare,draw,clear,dispose,get reason(){return lost?"Context lost":blocked;}};
  }
  return {create,unsupported,corners};
})();
