const downloadButton = document.querySelector("#download-evaluation");
downloadButton.addEventListener("click", () => {
    const data = document.querySelector("#evaluation-download-data").textContent;
    const url = URL.createObjectURL(new Blob([data], {type: "application/json"}));
    const link = document.createElement("a");
    link.href = url;
    link.download = "opinion-evaluation.json";
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
});
