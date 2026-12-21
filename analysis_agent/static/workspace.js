for (const link of document.querySelectorAll("[data-open-preview]")) {
    link.addEventListener("click", () => {
        const target = document.getElementById(link.hash.slice(1));
        if (target instanceof HTMLDetailsElement) target.open = true;
    });
}
