/* Quantities and overlays are independent. A principal direction is an
   unsigned axis. Its stress sign is conveyed by colour, never by an arrow. */
"use strict";
const AnalyzerOverlay=(()=>{
  const labels={native:"None",flux:"Heat flux · W/m²",velocity:"Velocity · m/s",displacement:"Displacement · µm",
    axis1:"σ₁ axis · MPa",axis3:"σ₃ axis · MPa",ellipsoid:"Stress ellipsoid · MPa",
    shear:"Shear · MPa",traction:"3D traction · MPa"};
  const tensor=mode=>["axis1","axis3","ellipsoid"].includes(mode);
  function choices(scope,field,fields,cut){
    const has=id=>fields.some(f=>f.id===id);
    const ids=["native"];
    const bonded=/^(slice_)?(normal|shear|traction)$/.test(field);
    if(bonded)ids.splice(0,1,"shear","traction");
    if(["T","T_flux"].includes(field)&&has("T_flux"))ids.push("flux");
    if(scope==="fluid"&&["p","p_rgh","speed","T","T_flux"].includes(field)&&has("U"))ids.push("velocity");
    if(scope==="body"&&/^(vm|principal|minimum|S(xx|yy|zz|xy|xz|yz)|slice_(normal|shear|traction))$/.test(field)){
      ids.push("axis1","axis3","ellipsoid");
      if(has("U"))ids.push("displacement");
      if(cut&&!bonded)ids.push("shear","traction");
    }
    const fallback=bonded?(field.endsWith("traction")?"traction":"shear"):"native";
    return {items:ids.map(id=>[id,labels[id]]),fallback};
  }
  function configure(state,fields,options,$){
    const {items,fallback}=choices(state.scope,state.field,fields,!!state.plane);
    if(state.field==="T_flux"||state.overlay==="flux"||!items.some(([id])=>id===state.overlay))state.overlay="native";
    const selected=state.field==="T_flux"?"flux":state.overlay==="native"?fallback:state.overlay;
    options($("overlay"),items,selected);
    $("overlay-label").hidden=items.length<2;
    $("vector-label").lastChild.textContent=tensor(selected)?"Show overlay":"Show arrows";
    const signs=tensor(selected);
    const palette=signs?[["auto","Red + / blue −"],["alternate","Orange + / teal −"]]:
      [["auto","Auto contrast"],["dark","Ink"],["white","White"],["blue","Blue"]];
    options($("overlay-colour"),palette,state[signs?"stressColour":"arrowColour"]);
    return selected;
  }
  // The projected ellipse is the image of the unit sphere under Jσ.
  // Its shape remains defined even for a repeated eigenvalue.
  function ellipse(cols){
    let a=0,b=0,c=0;
    for(const [x,y] of cols){a+=x*x;b+=x*y;c+=y*y;}
    const d=Math.hypot(a-c,2*b);
    return [Math.sqrt((a+c+d)/2),Math.sqrt(Math.max(0,(a+c-d)/2)),Math.atan2(2*b,a-c)/2];
  }
  function draw(ctx,view,frame,options,k,caption){
    const {dpr,w,h,proj}=frame,mode=options.overlay;
    const colours=options.overlayColour==="alternate"?["#c05200","#007e78"]:["#c22b35","#1559bb"];
    const all=mode==="ellipsoid",axes=all?[1,2,3]:[mode==="axis1"?1:3];
    const spacing=options.density==="sparse"?66:42,occupied=new Set();
    const stroke=(colour,width)=>{ctx.strokeStyle=colour;ctx.lineWidth=width;ctx.stroke();};
    ctx.save();
    ctx.lineCap="round";
    for(const [piece,{plot}] of view.series.entries()){
      const e=plot.extras;
      if(!e?.glyph_MPa)continue;
      const {visible,point}=frame.frames[piece];
      visible.forEach(i=>{
        if(!(e.glyph_MPa[i]>0))return;
        const at=point(i),x=at[0]/dpr,y=at[1]/dpr;
        if(x<0||y<0||at[0]>=w||at[1]>=h)return;
        const cell=Math.floor(x/spacing)+","+Math.floor(y/spacing);
        if(options.density!=="all"&&occupied.has(cell))return;
        // Use half-length for both the ellipsoid radii and the axis key.
        const project=v=>proj.vector(v,k/2,at);
        if(all){
          const {Sxx,Sxy,Sxz,Syy,Syz,Szz}=e;
          const radii=ellipse([[Sxx[i],Sxy[i],Sxz[i]],[Sxy[i],Syy[i],Syz[i]],[Sxz[i],Syz[i],Szz[i]]].map(project));
          ctx.beginPath();ctx.ellipse(x,y,...radii,0,2*Math.PI);
          ctx.fillStyle="rgba(255,255,255,.23)";ctx.fill();
          stroke("#fff",2.2);stroke("#28394d",.85);
        }
        for(const j of axes){
          const s=e["sigma"+j+"_MPa"][i];
          if(!s||!e["axis"+j+"_valid"][i])continue;
          const [dx,dy]=project(["x","y","z"].map(c=>e["e"+j+c][i]*s));
          if(Math.hypot(dx,dy)<1e-7)continue;
          ctx.beginPath();ctx.moveTo(x-dx,y-dy);ctx.lineTo(x+dx,y+dy);
          stroke("#fff",3.6);stroke(colours[s>0?0:1],1.9);
        }
        occupied.add(cell);
      });
    }
    const right=w/dpr-12,span=Math.min(42,right*.22);
    ctx.textAlign="right";
    ctx.beginPath();ctx.moveTo(right-span,12);ctx.lineTo(right,12);stroke("#fff",4);stroke(options.ink,1.8);
    caption(right,28,(view.role==="delta"?"Δσ · ":"")+labels[mode].split(" · ")[0]+" · "+AnalyzerData.num(span/k)+" MPa");
    for(const [i,name] of ["+ Tension","− Compression"].entries()){
      const y=42+15*i;
      caption(right-21,y,name);
      ctx.beginPath();ctx.moveTo(right-14,y-4);ctx.lineTo(right,y-4);stroke("#fff",5);stroke(colours[i],3);
    }
    ctx.restore();
  }
  return {choices,configure,tensor,labels,ellipse,draw};
})();
