
document.addEventListener("DOMContentLoaded", function () {
    const forms = document.querySelectorAll("form[data-confirm]");

    forms.forEach(function (form) {
        form.addEventListener("submit", function (event) {
            if (!confirm("Are you sure you want to continue?")) {
                event.preventDefault();
            }
        });
    });
});
