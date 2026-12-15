/* One off-thread, orthographic depth buffer for the whole result picker.
   Mesh packets contain two u32 counts, xyz float32 and triangle indices u32. */
"use strict";
const width=640,height=360,limit=24*1024*1024;
const meshes=new Map();
let used=0;

async function load({key,id}){
  const cached=meshes.get(key);
  if(cached){
    meshes.delete(key);meshes.set(key,cached);
    return cached;
  }
  if(![key,id].every(s=>/^[0-9a-f]{64}$/.test(s)))throw Error("Invalid surface reference");
  const res=await fetch("/api/analyzer/source/"+id+"/surface/"+key,{cache:"no-store"});
  if(!res.ok)throw Error("STEP preview unavailable");
  const buffer=await res.arrayBuffer();
  const [n,m]=new Uint32Array(buffer,0,2);
  if(!n||!m||n>180000||m>300000||buffer.byteLength!==8+12*(n+m))throw Error("Invalid preview packet");
  const mesh={xyz:new Float32Array(buffer,8,n*3),faces:new Uint32Array(buffer,8+n*12),size:buffer.byteLength};
  while(used+mesh.size>limit){
    const oldest=meshes.keys().next().value;
    used-=meshes.get(oldest).size;meshes.delete(oldest);
  }
  used+=mesh.size;meshes.set(key,mesh);
  return mesh;
}

function project(xyz,angle){
  const out=new Float32Array(xyz.length);
  const c=Math.cos(angle),s=Math.sin(angle),tilt=.61;
  const a=Math.cos(tilt),b=Math.sin(tilt);
  let left=Infinity,right=-Infinity,top=Infinity,bottom=-Infinity;
  for(let i=0;i<xyz.length;i+=3){
    const x=xyz[i]*c+xyz[i+1]*s,y=-xyz[i]*s+xyz[i+1]*c,z=xyz[i+2];
    const v=-y*b-z*a;
    out[i]=x;out[i+1]=v;out[i+2]=z*b-y*a;
    left=Math.min(left,x);right=Math.max(right,x);
    top=Math.min(top,v);bottom=Math.max(bottom,v);
  }
  const scale=.88*Math.min(width/(right-left),height/(bottom-top));
  if(!Number.isFinite(scale))throw Error("Empty STEP projection");
  for(let i=0;i<out.length;i+=3){
    out[i]=width/2+(out[i]-(left+right)/2)*scale;
    out[i+1]=height/2+(out[i+1]-(top+bottom)/2)*scale;
    out[i+2]*=scale;
  }
  return out;
}

function render({xyz,faces},angle){
  const p=project(xyz,angle),z=new Float32Array(width*height).fill(-Infinity);
  const rgba=new Uint8ClampedArray(width*height*4);
  for(let i=0;i<faces.length;i+=3){
    const a=faces[i]*3,b=faces[i+1]*3,c=faces[i+2]*3;
    const x=p[a],y=p[a+1],d=p[a+2];
    const u=p[b]-x,v=p[b+1]-y,w=p[b+2]-d;
    const h=p[c]-x,k=p[c+1]-y,l=p[c+2]-d;
    const nx=v*l-w*k,ny=w*h-u*l,nz=u*k-v*h;
    if(Math.abs(nz)<1e-6)continue;
    const lum=Math.abs(-.38*nx-.62*ny+.68*nz)/Math.hypot(nx,ny,nz);
    const value=94+140*lum;
    const xmax=Math.floor(Math.max(x,p[b],p[c])),xmin=Math.ceil(Math.min(x,p[b],p[c]));
    const ymax=Math.floor(Math.max(y,p[b+1],p[c+1])),ymin=Math.ceil(Math.min(y,p[b+1],p[c+1]));
    for(let j=ymin;j<=ymax;j++)for(let t=xmin;t<=xmax;t++){
      const s=((t-x)*k-(j-y)*h)/nz,r=((j-y)*u-(t-x)*v)/nz;
      if(s<0||r<0||s+r>1)continue;
      const idx=j*width+t,depth=d+s*w+r*l;
      if(depth<=z[idx])continue;
      z[idx]=depth;
      const o=idx*4;
      rgba[o]=value-15;rgba[o+1]=value;rgba[o+2]=value+14;rgba[o+3]=255;
    }
  }
  // Outline silhouettes and depth breaks, never tessellation edges.
  for(let i=width;i<z.length-width;i++){
    if(z[i]-Math.min(z[i-1],z[i+1],z[i-width],z[i+width])>4){
      rgba[4*i]=47;rgba[4*i+1]=65;rgba[4*i+2]=83;
    }
  }
  return rgba;
}

self.onmessage=async({data})=>{
  try{
    const pixels=render(await load(data),data.angle);
    self.postMessage({pixels,width,height},[pixels.buffer]);
  }catch(error){self.postMessage({error:error.message});}
};
