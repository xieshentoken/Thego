/* Binary rows are views on one typed array. Keep a large fluid grid contiguous,
   instead of allocating a separate JS object for every triple. */
"use strict";
const AnalyzerData = (() => {
  function unpack(data) {
    if (!data || data.base64===undefined) return data;
    const {dtype,width,base64}=data;
    const Type=dtype==="i4"?Int32Array:dtype==="f8"?Float64Array:null;
    if(!Type || ![1,3].includes(width))throw Error("Invalid field encoding.");
    let bytes;
    if(Uint8Array.fromBase64)bytes=Uint8Array.fromBase64(base64);
    else {
      const binary=atob(base64);
      bytes=new Uint8Array(binary.length);
      for(let i=0;i<binary.length;i++)bytes[i]=binary.charCodeAt(i);
    }
    if(bytes.byteLength%(width*Type.BYTES_PER_ELEMENT))throw Error("Truncated field data.");
    const values=new Type(bytes.buffer);
    return rows(values,width);
  }
  function rows(values,width){
    if(width===1)return values;
    const rows=values.length/3;
    const at=i=>values.subarray(i*3,i*3+3);
    return new Proxy({
      length:rows,packed:values,byteLength:values.byteLength,at,
      forEach(fn){for(let i=0;i<rows;i++)fn(at(i),i);},
      *[Symbol.iterator](){for(let i=0;i<rows;i++)yield at(i);},
    },{get(target,key){
      if(typeof key==="string" && key>>>0<rows && String(key>>>0)===key)return at(Number(key));
      return target[key];
    }});
  }
  function decode(result) {
    for(const role of ["a","b","delta"]){
      const p=result[role];
      if(!p)continue;
      for(const name of ["xyz","ids","values","vectors","points","triangles","samples","displacement"])
        p[name]=unpack(p[name]);
      for(const [name,field] of Object.entries(p.extras||{}))p.extras[name]=unpack(field);
      const n=p.values?.length;
      if(!n||p.xyz?.length!==n||p.ids?.length!==n||!p.stats||
         Object.values(p.extras||{}).some(a=>a.length!==n)||(p.vectors&&p.vectors.length!==n)||(p.samples&&p.samples.length!==p.triangles?.length))
        throw Error("Inconsistent field lengths for "+role.toUpperCase()+".");
    }
    return result;
  }
  const scopes={body:"Bodies",interface:"Interfaces",surface:"Exterior faces",solid:"Solid regions",
    fluid:"Fluid regions",patch:"Boundary patches",wall:"Wetted walls",projection:"Projected nodes"};
  const scopeHelp={
    body:"Inspect stress, strain, displacement or temperature on solid parts.",
    interface:"Inspect the shared faces of bonded parts. Choose a side for local results.",
    surface:"Inspect exposed outer faces of a solid part, excluding bonded interfaces.",
    solid:"Show the solid regions of the thermal mesh and their cell fields.",
    fluid:"Show fluid regions and their temperature, flow or pressure fields.",
    patch:"Inspect named mesh boundaries such as inlets, outlets and walls.",
    wall:"Inspect heat transfer on solid faces in contact with the fluid.",
    projection:"Show thermal results mapped onto solid mesh nodes for mechanical analysis."
  };
  const quantityHelp={
    vm:"Non-negative equivalent stress for assessing ductile yielding. It does not distinguish tension from compression.",
    principal:"Largest principal stress σ₁. Look for positive peaks to locate tensile concentrations.",
    minimum:"Smallest principal stress σ₃. Negative values identify compression.",
    strain:"Equivalent deviatoric strain. Look for local concentrations of distortion.",
    T:"Absolute temperature in kelvin. Where available, heat flux arrows show the direction and strength of heat flow.",
    rise:"Temperature minus the stress-free reference. Negative values indicate cooling.",
    vd:"Percentage of each element’s volume occupied by diamond.",
    xy_jump:"Largest change in diamond fraction across an adjacent design face in the same XY layer, in percentage points.",
    xy_slope:"Largest absolute change divided by the XY distance between volume-weighted voxel centres. Fixed copper is excluded.",
    xy_boundary:"1 marks a cell touching a different recipe in this design layer. 0 elsewhere.",
    xy_excess:"Amount above this result’s XY threshold in percentage points. A soft run may exceed the threshold.",
    E_jump:"Largest Young’s modulus difference across a face in this body, including the fixed copper.",
    cte_jump:"Largest thermal expansion coefficient difference across a face in this body, including the fixed copper.",
    warp:"Out-of-plane displacement relative to a fitted plane, with rigid tilt removed.",
    normal:"Signed stress across the bond. Positive means tension and negative means compression.",
    shear:"Magnitude of tangential stress on the bond. Inspect load transfer along the interface.",
    traction:"Magnitude of the total force per bonded area, including normal and shear components.",
    slice_normal:"Signed stress perpendicular to the cut. Positive means tension.",
    slice_shear:"Magnitude of tangential stress acting parallel to the cut.",
    slice_traction:"Magnitude of the total force per unit area across the cut.",
    speed:"Magnitude of fluid velocity. Overlay velocity when U is available.",
    p:"Static pressure in the saved pressure reference. This is not a pressure drop.",
    p_rgh:"Pressure with the hydrostatic contribution removed.",
    h:"Local effective heat transfer coefficient held fixed in the thermal model.",
    Tref:"Local reference temperature used to linearise wall heat transfer.",
    q_conv:"Convective heat flow per unit area. Positive means heat leaves the solid.",
    q_rad:"Radiative heat flow per unit area. Positive means heat leaves the solid.",
    q_total:"Sum of convective and radiative heat flux. Positive means heat leaves the solid."
  };
  function fieldHelp({id,unit,label}){
    if(/^U[xyz]?$/.test(id)){
      const name=unit==="m/s"?"fluid velocity":"displacement";
      return id==="U"?"Colour shows the magnitude of "+name+". Arrows show direction.":
        "Signed component of "+name+" along the global "+id[1].toUpperCase()+" axis.";
    }
    if(/^gamma_(xy|yz|xz)$/.test(id))return "Engineering shear strain in the "+id.slice(-2).toUpperCase()+" plane, twice the tensor shear strain.";
    if(/^[SE][xyz]{2}$/.test(id)){
      const kind=id[0]==="S"?"stress":"strain";
      const axes=id.slice(1).toUpperCase();
      if(axes[0]===axes[1])return "Normal "+kind+" along the global "+axes[0]+" axis. Positive means "+(kind==="stress"?"tension.":"extension.");
      return "Signed "+(kind==="strain"?"tensor ":"")+"shear "+kind+" in the global "+axes+" plane."+
        (kind==="strain"?" Half the engineering shear strain.":"");
    }
    return quantityHelp[id]||label;
  }
  const names={normal:"Normal stress",shear:"Shear",traction:"Traction 3D",
    slice_normal:"Slice normal",slice_shear:"Slice shear",slice_traction:"Slice traction"};
  const label=f=>f.id==="T_flux"?"Temperature · K / Heat flux · W/m²":(names[f.id]||f.label)+(f.unit?" · "+f.unit:"");
  const has=(item,id)=>item.fields.some(f=>f.id===id)||!!item.sliceFields?.some(f=>f.id===id);
  const preferred=(regions,scope)=>regions.find(r=>has(r,scope==="interface"?"normal":scope==="body"?"vm":"T"))||regions.find(r=>r.fields.length);
  function fields(selected,slice=false){
    const first=selected[0];
    const choices=[...(first?.fields||[]),...(slice?first?.sliceFields||[]:[])];
    const common=choices.filter(f=>selected.every(r=>has(r,f.id)));
    const priority=["normal","shear","traction","vm","T"];
    const score=f=>priority.indexOf(f.id)<0?100:priority.indexOf(f.id);
    return common.sort((a,b)=>score(a)-score(b));
  }
  // Patch fields vary across solid and fluid boundaries. Keep the menu
  // independent of visibility so that All can never change the quantity.
  function patchFields(group){
    const byId=new Map();
    for(const r of group)for(const f of r.fields)if(!byId.has(f.id))byId.set(f.id,f);
    return fields([{fields:[...byId.values()]}]);
  }
  const material=id=>["vd","xy_jump","xy_slope","xy_boundary","xy_excess","E_jump","cte_jump"].includes(id);
  // Keep design quantities reachable even when visible solids include fixed parts.
  function bodyFields(group,selected,slice){
    const choices=fields(selected,slice);
    const existing=new Set(choices.map(f=>f.id));
    return choices.concat(patchFields(group).filter(f=>material(f.id)&&!existing.has(f.id)));
  }
  function patchSelection(group,selected,field,previous){
    const candidates=group.filter(r=>has(r,field));
    const ids=new Set(selected.map(r=>r.id));
    if(previous&&group.every(r=>!has(r,previous)||ids.has(r.id)))return candidates;
    const keep=candidates.filter(r=>ids.has(r.id));
    return keep.length?keep:candidates.slice(0,1);
  }
  const num=v=>v==null?"Unavailable":Number.isFinite(v)?String(+v.toPrecision(7)):String(v);
  const vector=v=>Array.from(v,num).join(", ");
  const key=role=>role==="delta"?"B − A":role.toUpperCase();
  function stats(plot) {
    const s=plot.stats;
    const rows=[["Samples",s.count.toLocaleString("en")],["Coverage",num(s.coverage)+"%"]];
    if(s.totalWeight!=null){
      rows.push(["Weighted mean",num(s.mean)],["P95",num(s.p95)],["P99",num(s.p99)],
        ["Positive",num(s.positive)+"%"],["Negative",num(s.negative)+"%"],["Zero",num(s.zero)+"%"]);
    }else rows.push(["Weights","Unavailable"]);
    if(s.maxVector!=null)rows.push([plot.extras?.glyph_MPa?"Overlay peak · MPa":plot.vectorUnit==="W/m²"?"Max |q| · W/m²":"Max vector norm",num(s.maxVector)]);
    if(s.integral!=null)rows.push(["Integral · "+s.integralUnit,num(s.integral)]);
    if(s.normalForce_N!=null)rows.push(["Normal force · N",num(s.normalForce_N)],["Shear resultant · N",num(s.shearForce_N)]);
    const residual=plot.extras?.residual_N;
    if(residual){
      let peak=0;
      for(const n of residual)peak=Math.max(peak,Math.abs(n));
      rows.push(["Max residual · N",num(peak)]);
    }
    return rows;
  }
  function probe(plot,index,role,plane){
    const rows=[["Sample ID",String(plot.ids[index])],["XYZ · mm",vector(plot.xyz[index])],["Value · "+plot.unit,String(plot.values[index])]];
    if(plot.vectors){
      const v=plot.vectors[index], mag=Math.hypot(...v),unit=plot.vectorUnit||plot.unit;
      const flux=unit==="W/m²",name=role==="delta"?"Δq":"q";
      if(plane){
        const normal=plane[0]*v[0]+plane[1]*v[1]+plane[2]*v[2];
        const tangent=Array.from(v,(x,i)=>x-normal*plane[i]);
        rows.push(["In-plane · "+unit,vector(tangent)],["Normal · "+unit,num(normal)]);
      }
      const angle=mag ? Array.from(v,t=>Math.acos(Math.max(-1,Math.min(1,t/mag)))*180/Math.PI) : null;
      rows.push([(flux?name+" (x, y, z)":"Vector")+" · "+unit,vector(v)],
        [flux?"|"+name+"| · "+unit:(role==="delta"?"‖vB − vA‖":"Magnitude"),num(mag)],
        ["Angles · °",angle?vector(angle):"Undefined"]);
    }
    const e=plot.extras;
    if(e?.glyph_MPa){
      for(const j of [1,2,3]){
        const name=role==="delta"?"σ"+j+"(Δσ)":"σ"+j;
        rows.push([name+" · MPa",num(e["sigma"+j+"_MPa"][index])],
          ["Axis "+j,e["axis"+j+"_valid"][index]?"± ("+vector(["x","y","z"].map(c=>e["e"+j+c][index]))+")":"Repeated · undefined"]);
      }
    }
    for(const [name,data] of Object.entries(e||{})){
      if(e?.glyph_MPa&&/^(axis[123]_valid|sigma[123]_MPa|e[123][xyz]|glyph_MPa)$/.test(name))continue;
      const v=data[index];
      rows.push([name.replaceAll("_"," "),typeof v==="number"?num(v):vector(v)]);
    }
    return rows;
  }
  function sample(plot,id){
    let index=plot.ids.indexOf(id);
    if(index<0)return {error:"No sample with this ID in the selection."};
    if(plot.ids.indexOf(id,index+1)>=0)return {error:"This ID covers several samples. Select a point on the plot."};
    return {index};
  }
  function ports(metrics={}){
    const names=Object.entries(metrics).filter(([k,v])=>/^port_(inlet|outlet).*_Pa$/i.test(k)&&Number.isFinite(v)).map(([k])=>k.slice(5,-3));
    return {inlet:names.filter(n=>/^inlet/i.test(n)),outlet:names.filter(n=>/^outlet/i.test(n))};
  }
  function pressure(metrics,inlet,outlet){
    const saved=ports(metrics);
    if(!saved.inlet.includes(inlet)||!saved.outlet.includes(outlet))return null;
    const drop=metrics["port_"+inlet+"_Pa"]-metrics["port_"+outlet+"_Pa"];
    return {inlet,outlet,pressure_drop_Pa:drop,weight:"area"};
  }
  return {scopeHelp,fieldHelp,sample,ports,pressure,decode,unpack,rows,scopes,label,preferred,has,fields,material,bodyFields,patchFields,patchSelection,num,vector,key,stats,probe};
})();

