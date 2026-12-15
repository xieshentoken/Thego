/* Native single-select values can include unbounded project, part and material names.
   Give the closed value its own clipping box, leaving menu options and keyboard handling native. */
const SelectLabel = (() => {
  const markup = globalThis.HTMLSelectedContentElement && CSS.supports("appearance", "base-select")
    ? '<button type="button"><selectedcontent></selectedcontent></button>' : "";
  function fit(select) {
    if (markup && !select.multiple && !select.hasAttribute("size") && !select.querySelector("selectedcontent")) {
      select.insertAdjacentHTML("afterbegin", markup);
    }
  }
  return {markup, fit};
})();
