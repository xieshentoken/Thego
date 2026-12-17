/* Presentation only. Derive the explanation from the same selection as the plot. */
"use strict";
const AnalyzerHelp=(()=>{
  const controls={
    scope:["Scope","Choose where to sample results. Available quantities depend on the selected geometry."],
    field:["Quantity","The colour map represents this quantity. Choose an overlay separately."],
    overlay:["Overlay","Draw directions or vectors over the colour map."],
    side:["Observation side","Read local results on the selected part. Its outward normal sets the traction direction."],
    "heat-flux":["Heat flux arrows","Show heat flow in W/m² over temperature in K. The arrow length represents flux magnitude."],
    ranges:["Colour range","Global uses all parts with this quantity in the scope. Visible rescales to the parts shown."],
    edges:["Mesh edges","Outline the mesh on the plotted geometry to inspect local resolution."],
    extrema:["Mark extrema","Locate the minimum and maximum values in the displayed results."],
    deform:["Deformation ×","0× shows the original shape. 1× shows actual displacement. 100× magnifies it a hundredfold. Values stay unchanged."],
    arrows:["Show arrows","Toggle the direction symbols. The underlying colour map stays the same."],
    "live-arrows":["Keep while moving","Keep full overlays during rotation, pan and zoom. CPU rendering can slow navigation on large meshes."],
    "overlay-colour":["Overlay colour","Choose a colour scheme for the overlay independently of the field legend."],
    density:["Density","Choose how many symbols to draw. Sampling affects the display only."],
    scale:["Overlay scale","Adjust the drawn lengths of arrows, axes or ellipsoid radii. Use the scale key to read magnitudes. Values stay unchanged."],
    renderer:["3D navigation","Auto uses WebGL 2 when available. Probes, final rendering and exports use the CPU."]
  };
  const menus={
    density:{sparse:"Leave more space between symbols to reveal the colour map.",auto:"Space symbols on screen to limit overlap as you zoom.",all:"Draw all visible samples. Dense meshes can overlap and slow navigation."},
    renderer:{auto:"Use accelerated navigation when supported, with CPU fallback.",cpu:"Use CPU rendering for navigation as well as final views."},
    "slice-vector-mode":{plane:"Project arrows onto the cut to inspect tangential motion or load.",normal:"Show only the component normal to the cut. ⊙ points toward you and ⊗ away.",full:"Show the full vector with tangential and normal components."},
    plane:{x:"Cut parallel to YZ. The plane normal follows X.",y:"Cut parallel to XZ. The plane normal follows Y.",z:"Cut parallel to XY. The plane normal follows Z.",custom:"Specify the cut normal and position in undeformed coordinates."}
  };
  function palette(alternate){
    return alternate?"Orange + / teal −":"Red + / blue −";
  }
  function colour(code,tensor){
    if(tensor)return palette(code==="alternate")+". Axis colours indicate the sign of the principal value.";
    return code==="auto"?"Adjust arrow contrast to the local background. Colour carries no stress sign.":
      "Use a fixed arrow colour for contrast. Direction and length encode the vector.";
  }
  function overlay(id,state){
    const delta=state.mode==="difference";
    if(AnalyzerOverlay.tensor(id)){
      const sign=palette(state.stressColour==="alternate");
      const subject=delta?"σB − σA":"stress";
      const shape=id==="ellipsoid"?"Three principal axes of "+subject+". Radii ∝ |σᵢ|.":
        (id==="axis1"?"Largest":"Smallest")+" principal axis of "+subject+". ± directions are equivalent. Length ∝ |σ|.";
      return shape+" "+sign+(delta?" (change).":" (tension / compression).")+" Non-unique axes hidden.";
    }
    const plane=state.scope==="interface"?"bond":"cut";
    const text={
      native:"Show only the colour map. Select an overlay to inspect directions.",
      flux:"Heat flow per area in W/m²."+(state.scope==="fluid"?" Conduction only.":state.scope==="body"||state.scope==="projection"?" From mapped temperatures.":""),
      velocity:"Fluid velocity in m/s. Arrows follow the flow.",
      displacement:"Motion of the material in µm. Arrows follow displacement.",
      shear:"Tangential traction along the "+plane+" in MPa. Use it to inspect sliding loads.",
      traction:"Total force per area across the "+plane+" in MPa. t = σ·n includes normal and shear components."
    };
    return text[id]+(id!=="native"&&delta?" Arrows show the vector difference B − A.":"");
  }
  function side(index,multiple){
    return (multiple?"Read the "+(index?"second":"first")+" part of each pair. ":"Read local values on this part. ")+
      "Switching sides reverses the outward normal used for traction.";
  }
  function field(f,state){
    const description=AnalyzerData.fieldHelp(f);
    if(state.mode!=="difference")return description;
    return description+(/^(U|(slice_)?(shear|traction))$/.test(f.id)?" Colour shows ‖vB‖ − ‖vA‖.":" Colour shows B − A.");
  }
  function summary(state,layer,shown,quantity){
    const delta=state.mode==="difference",id=state.field;
    const magnitude=/^(U|(slice_)?(shear|traction))$/.test(id);
    const signed=/^(slice_)?normal$/.test(id);
    const lines=[];
    if(layer!=="native"||delta){
      lines.push("Colour · "+quantity+(delta?(magnitude?" · ‖vB‖ − ‖vA‖":" · B − A"):""));
    }
    if(signed&&!delta)lines.push("Tension + / compression −");
    if(!delta&&id==="speed"&&layer==="native")lines.push("Scalar speed.");
    if(!shown)return lines.join("\n");
    if(AnalyzerOverlay.tensor(layer)){
      lines.push(AnalyzerOverlay.labels[layer]+" · "+(delta?"axes of σB − σA":"principal directions"),
        palette(state.stressColour==="alternate")+(delta?" · change":" · tension / compression"));
    }else if(layer!=="native"||id==="U"){
      lines.push("Arrows · "+(layer==="native"?quantity:AnalyzerOverlay.labels[layer])+(delta?" · vB − vA":""));
      if(layer==="flux"){
        if(state.scope==="fluid")lines.push("Conduction only.");
        if(["body","projection"].includes(state.scope))lines.push("From mapped temperatures.");
        lines.push("3D length ∝ |q| · ⊙ toward · ⊗ away");
      }
    }
    return lines.join("\n");
  }
  return {controls,menus,colour,overlay,side,field,summary};
})();
