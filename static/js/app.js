// Vande Barath Train Reservation - frontend helpers
// Seat map interactivity is inline in seat_map.html

const finishPageLoading = () => {
    document.documentElement.classList.remove("page-loading");
};

if (document.documentElement.classList.contains("page-loading")) {
    if (document.readyState === "complete") {
        finishPageLoading();
    } else {
        window.addEventListener("load", finishPageLoading, { once: true });
        window.setTimeout(finishPageLoading, 10000);
    }
}

document.querySelectorAll(".swap-button").forEach(button => {
    button.addEventListener("click", () => {
        const form = button.closest("form");
        const from = form.querySelector('[name="from"]');
        const to = form.querySelector('[name="to"]');
        [from.value, to.value] = [to.value, from.value];
    });
});
