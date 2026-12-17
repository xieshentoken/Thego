/* A ticket is kept in memory for one checked path. Only status reads are retried. */
const StorageMove = (() => {
  const labels = {stopping:"Stopping Thego", checking:"Rechecking storage", copying:"Copying files",
    hashing:"Hashing originals", verifying:"Verifying copy", starting:"Starting Thego",
    returning:"Restoring original location"};
  function create({dlg,find,api,run,status,size,show}) {
    const destination = find("destination"), progress = find("progress"), report = find("report");
    const post = (route,data) => api("/migration/"+route,{method:"POST",headers:{"Content-Type":"application/json"},
      body:JSON.stringify(data)});
    const latest = () => api("/migration/status",{cache:"no-store",signal:AbortSignal.timeout(5000)});
    let ticket, migrating = false, ready = false;
    function note(text, error=false) {
      report.hidden = !text;
      report.classList.toggle("st-error",error);
      find("summary").textContent = text;
    }
    function invalidate() {
      ticket = null;
      find("review").hidden = find("reload").hidden = progress.hidden = true;
      find("copy").disabled = find("start").disabled = true;
      find("check").disabled = !ready || !destination.value.trim();
      note("");
      status();
    }
    function result(job, active) {
      if (job.stage === "done") {
        note("Verified "+job.verified_entries+" entries · "+job.target+" · SHA-256 "+job.tree_sha256+
          ". The original was retained.");
      } else if (job.stage === "failed") {
        note("Last migration failed. "+job.error+" Active location: "+active+
          ". Any partial copy has been left in place.",true);
      }
    }
    async function reset(info) {
      find("location").textContent = info.path;
      destination.value = info.pending || "";
      ready = info.managed && !info.pending;
      find("choose").disabled = destination.disabled = !ready;
      find("cancel-copy").hidden = !info.pending;
      find("later").hidden = !ready;
      find("later").open = false;
      find("copy-info").textContent = info.pending ? "Copy scheduled for next launch." :
        !ready ? "Start Thego with its managed launcher to migrate." :
        info.failed ? "Scheduled copy failed. The original location is active." :
        "Choose a trusted parent folder. Thego adds “Thego Data” and keeps the original.";
      invalidate();
      if (ready) {
        let job;
        try { job = await latest(); }
        catch (err) {
          ready = false;
          find("choose").disabled = destination.disabled = true;
          note("Migration controls unavailable. "+err.message,true);
          return;
        }
        if (labels[job.stage]) { show("Settings"); await follow(job.id); }
        else result(job,info.path);
      }
    }
    async function follow(id) {
      report.scrollIntoView({block:"nearest"});
      progress.hidden = false;
      progress.removeAttribute("value");
      let missed = 0;
      for (;;) {
        try {
          const job = await latest();
          if (job.id !== id) throw Error();
          if (["done","failed"].includes(job.stage)) {
            const info = await api("",{signal:AbortSignal.timeout(5000)});
            find("location").textContent = info.path;
            find("free").textContent = size(info.available)+" available";
            progress.hidden = job.stage === "failed";
            progress.value = 1;
            result(job,info.path);
            break;
          }
          missed = 0;
          let suffix = "";
          if (job.size && job.bytes != null) {
            progress.value = Math.min(.99, job.bytes/(3*job.size));
            suffix = " · "+Math.floor(100*progress.value)+"%";
          }
          note((labels[job.stage] || "Migrating")+suffix+" · "+job.target);
        } catch {
          if (++missed >= 60) {
            note("Status unavailable. Reopen Thego with the launcher and check Storage before retrying.",true);
            break;
          }
          note("Reconnecting to Thego…");
        }
        await new Promise(resolve=>setTimeout(resolve,900));
      }
      find("reload").hidden = false;
      find("reload").scrollIntoView({block:"nearest"});
    }
    destination.oninput = invalidate;
    find("choose").onclick = () => run(async()=>{
      const {path} = await post("choose",{});
      if (path) { destination.value = path; invalidate(); }
    },"Choose a parent folder in macOS…");
    find("check").onclick = () => run(async()=>{
      invalidate();
      note("Checking permissions, files, space and active jobs…");
      try {
        ticket = await post("check",{path:destination.value.trim()});
        destination.value = ticket.target;
        note("Checks passed · "+ticket.projects+(ticket.projects===1?" project · ":" projects · ")+
          ticket.files.toLocaleString()+(ticket.files===1?" file · ":" files · ")+
          size(ticket.size)+" required · "+size(ticket.free)+" free. Valid for 10 minutes."+
          (ticket.missing_uniform ? " OpenFOAM links with missing targets: "+ticket.missing_uniform+
            ". These links will be preserved as found." : ""));
        find("copy").disabled = find("start").disabled = false;
        report.scrollIntoView({block:"nearest"});
      } catch (err) { note(err.message,true); }
    },"Checking migration…");
    find("start").onclick = () => {
      if (!ticket) return;
      find("confirm-text").textContent = "Restart now and copy all projects and private connection settings to "+
        ticket.target+"? Save edits first. Keep both disks connected. Thego will switch after verification.";
      find("review").hidden = false;
      find("back").focus();
    };
    find("back").onclick = () => { find("review").hidden = true; find("start").focus(); };
    find("reload").onclick = () => location.reload();
    dlg.addEventListener("cancel",e=>{ if (migrating) e.preventDefault(); });
    find("confirm").onclick = () => run(async()=>{
      const checked = ticket;
      invalidate();
      if (!checked || checked.target !== destination.value) return "Check the destination again.";
      migrating = dlg.querySelector("header").inert = true;
      note("Preparing to restart…");
      try {
        try { await post("start",{path:checked.target, token:checked.token}); }
        catch (err) {
          if (err.http) { note(err.message,true); return; }
          // A disconnected POST can still have committed. Never send it again.
        }
        await follow(checked.id);
      } finally {
        migrating = dlg.querySelector("header").inert = false;
      }
    },"Keep both disks connected.");
    return {reset};
  }
  return {create};
})();
