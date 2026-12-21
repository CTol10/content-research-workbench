const postDirection = document.querySelector('select[name="direction"]');
for (const included of document.querySelectorAll('input[name^="include:"]')) {
    const comment = included.closest('fieldset');
    const fields = comment.querySelector('[data-annotation-fields]');
    const direction = comment.querySelector('select[name^="direction:"]');
    const groups = comment.querySelectorAll('[data-direction]');
    const update = () => {
        fields.hidden = !included.checked;
        fields.disabled = !included.checked;
        const selected = direction.value || postDirection.value;
        for (const group of groups) {
            const active = group.dataset.direction === selected;
            group.hidden = !active;
            group.open = active;
            for (const tag of group.querySelectorAll('select')) tag.disabled = !active;
        }
    };
    direction.addEventListener('change', update);
    included.addEventListener('change', update);
    postDirection.addEventListener('change', update);
    update();
}
