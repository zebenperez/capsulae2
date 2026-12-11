// One queue per import modal. Files and unsaved edits stay in this browser tab.
function createInvoiceBatch({
    root, input, submitButton, inspectFile, formatSize, resetPreview, setSelectedMethod,
    renderSelectedFile, setSubmitEnabled, closeCamera
}) {
    const modal = $("#common-modal");
    const panel = root.find(".invoice-import-panel");
    const list = panel.find(".invoice-batch");
    const notice = panel.find("#invoice-import-client-error");
    const limit = Number(input.attr("data-limit"));
    const maxBytes = Number(input.attr("data-max-bytes"));
    const csrf = root.find('[name="csrfmiddlewaretoken"]').val();
    const originalLabel = submitButton.html();
    const items = [];
    const createdSuppliers = new Set();
    let phase = "select";
    let checking = false;
    let busy = false;
    let current = null;
    let closed = false;

    const labels = {
        ready: "Listo", waiting: "En espera", processing: "Analizando…",
        review: "Analizada", saved: "Guardada", skipped: "Omitida", error: "Error"
    };
    const pending = () => items.filter(item => item.state === "review");
    const count = state => items.filter(item => item.state === state).length;

    function button(label, action, primary = false) {
        return $("<button>", {
            type: "button", text: label,
            class: "project-btn " + (primary ? "project-btn-primary" : "project-btn-ghost")
        }).on("click", action);
    }

    function possibleDuplicate(item) {
        return item.duplicate || (item.tax_id && item.number && items.some(other =>
            other !== item && other.tax_id === item.tax_id && other.number === item.number
        ));
    }

    function draw() {
        const selecting = phase === "select";
        const running = phase === "analyze";
        const finished = items.length - count("waiting") - count("processing");
        const size = items.reduce((sum, item) => sum + item.file.size, 0);
        let title = items.length + " de " + limit + " archivos · " + formatSize(size);
        if (running) title = "Procesados " + finished + " de " + items.length;
        if (phase === "summary") {
            const duplicates = items.filter(item => item.state === "skipped" && possibleDuplicate(item)).length;
            const linked = new Set(items.map(item => item.supplier_id).filter(Boolean));
            title = items.length + " archivos · Guardadas " + count("saved") +
                " · Pendientes " + count("review") + " · Omitidas " + count("skipped") +
                " (posibles duplicadas " + duplicates + ") · Errores " + count("error") +
                " · Proveedores identificados " + linked.size + " · Nuevos proveedores creados " + createdSuppliers.size;
        }
        list.prop("hidden", selecting && (items.length === 0 || singleFile() !== null));
        list.find("strong").text(title);
        list.find("progress").prop({hidden: !running, max: items.length || 1, value: finished});
        const rows = list.find("ul").empty();
        items.forEach(item => {
            const row = $("<li>").appendTo(rows);
            const info = $("<div>").appendTo(row);
            $("<b>").text(item.file.name).appendTo(info);
            const duplicate = item.state === "review" && possibleDuplicate(item);
            const status = duplicate ? "Posible duplicada" : labels[item.state];
            $("<small>").text(formatSize(item.file.size) + " · " + status +
                (item.error ? " · " + item.error : "")).appendTo(info);
            row.attr("data-status", duplicate ? "duplicate" : item.state);
            if (selecting) {
                button("Quitar", () => {
                    items.splice(items.indexOf(item), 1);
                    renderSelection();
                }).attr("aria-label", "Quitar " + item.file.name).prop("disabled", checking).appendTo(row);
            } else if (!running && item.state === "error" && item.mime) {
                button("Reintentar", () => analyze([item])).appendTo(row);
            } else if (!running && item.state === "review") {
                button("Revisar", () => review(item)).appendTo(row);
            }
        });
        if (!selecting) {
            root.find("h2").text(running ? "Analizando facturas" : "Resumen de importación");
            submitButton.prop("hidden", running).text(pending().length ? "Revisar facturas" : "Finalizar");
            root.find(".invoice-import-actions [data-bs-dismiss]").prop("hidden", !running && !pending().length);
            setSubmitEnabled(!running);
        }
    }

    function singleFile() {
        return items.length === 1 && items[0].mime ? items[0].file : null;
    }

    function renderSelection(message = "") {
        resetPreview();
        if (items.length) setSelectedMethod(items[items.length - 1].method);
        draw();
        submitButton.html(originalLabel);
        if (singleFile()) {
            renderSelectedFile(singleFile(), items[0].mime);
        } else {
            const valid = count("ready");
            if (valid) submitButton.text("Analizar " + valid + (valid === 1 ? " factura" : " facturas"));
            setSubmitEnabled(valid > 0);
        }
        notice.text(message).prop("hidden", !message);
    }

    async function repeated(file) {
        // Compare content only for matching sizes, including renamed copies on non-HTTPS sites.
        const candidates = items.filter(item => item.mime && item.file.size === file.size);
        if (!candidates.length) return false;
        const bytes = new Uint8Array(await file.arrayBuffer());
        for (const item of candidates) {
            const other = new Uint8Array(await item.file.arrayBuffer());
            let index = 0;
            while (index < bytes.length && bytes[index] === other[index]) index++;
            if (index === bytes.length) return true;
        }
        return false;
    }

    async function add(files, replace = false, method = "file") {
        input.val("");
        if (phase !== "select" || checking || !files.length || submitButton.data("loading")) return;
        checking = true;
        setSubmitEnabled(false);
        panel.find("button").prop("disabled", true);
        notice.text("Comprobando archivos…").prop("hidden", false);
        if (replace) items.length = 0;
        const warnings = [];
        for (const file of files) {
            if (items.length >= limit) {
                warnings.push("Máximo de " + limit + " archivos. Los restantes no se añadieron.");
                break;
            }
            try {
                if (file.size > maxBytes) throw new Error("Supera el máximo de " + formatSize(maxBytes));
                const mime = await inspectFile(file);
                if (await repeated(file)) {
                    warnings.push(file.name + " ya está en la selección.");
                    continue;
                }
                items.push({file, mime, method, state: "ready"});
            } catch (error) {
                items.push({file, state: "error", error: error.message});
            }
        }
        checking = false;
        panel.find("button").prop("disabled", false);
        renderSelection(warnings.join(" "));
    }

    root.on("dragover drop", event => {
        event.preventDefault();
        if (phase !== "select") return;
        if (event.type === "drop") {
            closeCamera(false);
            add(Array.from(event.originalEvent.dataTransfer.files));
        }
    });

    function summary() {
        phase = "summary";
        draw();
        root.prop("hidden", false);
        submitButton.trigger("focus");
    }

    async function analyze(queue) {
        if (busy || closed) return;
        busy = true;
        phase = "analyze";
        closeCamera(false);
        panel.children().not(list).prop("hidden", true);
        root.children(".project-muted").prop("hidden", true);
        queue.forEach(item => { item.state = "waiting"; item.error = ""; });
        const jobs = queue.values();
        async function worker() {
            for (const item of jobs) {
                if (closed || !root[0].isConnected) return;
                item.state = "processing";
                draw();
                const data = new FormData();
                data.set("csrfmiddlewaretoken", csrf);
                data.set("batch", "1");
                data.set("invoice_document", item.file);
                try {
                    const result = await $.ajax({
                        url: submitButton.data("url"), type: "POST", data,
                        contentType: false, processData: false, dataType: "json"
                    });
                    Object.assign(item, result, {state: "review"});
                } catch (xhr) {
                    item.state = "error";
                    item.error = xhr.responseJSON?.error || "No se pudo analizar el documento.";
                }
                if (!closed) draw();
            }
        }
        await Promise.all([worker(), worker()]);
        busy = false;
        if (!closed) summary();
    }

    // Detach the active form so field values and its event handlers survive navigation.
    function leaveReview() {
        if (!current) return;
        current.supplier_id = current.view.find('[name="supplier"]').val();
        current.view.detach();
        if (current.state !== "review") {
            current.view.remove();
            current.view = null;
        }
        current = null;
    }

    function mount(item, html) {
        if (html) {
            item.view = $("<div>", {class: "invoice-batch-review"}).insertAfter(root).html(html);
            item.view.on("supplierLinked", (event, supplier, created) => {
                if (created) createdSuppliers.add(supplier.id);
                for (const other of items) {
                    if (other === item || other.state !== "review") continue;
                    if (!other.view) {
                        if (created && other.tax_id === supplier.nif) other.supplier_id = String(supplier.id);
                        continue;
                    }
                    const form = other.view.find("#invoice-form");
                    form.triggerHandler("supplierAvailable", [supplier]);
                    other.supplier_id = form.find('[name="supplier"]').val();
                }
            });
            item.view.find(".invoice-batch-skip").on("click", () => advance(item, "skipped"));
            item.view.find(".invoice-batch-save").on("click", () => save(item));
            item.view.find("#invoice-form").on("submit", event => {
                event.preventDefault();
                save(item);
            });
            item.view.find("#invoice-import-reanalyze").on("click", () => reanalyze(item));
        } else {
            item.view.insertAfter(root);
        }
        current = item;
        root.prop("hidden", true);
        const index = items.indexOf(item);
        const prev = pending().filter(other => items.indexOf(other) < index).pop();
        const next = pending().find(other => items.indexOf(other) > index);
        const nav = item.view.find(".invoice-batch-nav").empty();
        $("<h2>", {tabindex: -1}).text("Factura " + (index + 1) + " de " + items.length +
            " · " + item.file.name).appendTo(nav).trigger("focus");
        nav.append(button("Anterior", () => review(prev)).prop("disabled", !prev),
            button("Volver al lote", () => { if (!busy) { leaveReview(); summary(); } }),
            button("Siguiente", () => review(next)).prop("disabled", !next));
        item.view.find(".invoice-batch-warning").prop("hidden", !possibleDuplicate(item))
            .text("Posible duplicada. Comprueba el NIF y el número de factura antes de guardar.");
    }

    async function review(item) {
        if (!item || busy || closed) return;
        busy = true;
        setWait();
        try {
            const html = item.view ? null : await $.get(item.review_url, null, null, "html");
            if (closed) return;
            if (!item.view && !html.includes("invoice-batch-save")) throw new Error();
            leaveReview();
            mount(item, html);
        } catch (xhr) {
            showError(xhr.status === 409 ? xhr.responseText : "No se pudo abrir la revisión. Vuelve a intentarlo.");
        } finally {
            busy = false;
            unsetWait();
        }
    }

    function advance(item, state) {
        if (busy) return;
        item.state = state;
        const next = pending().find(other => items.indexOf(other) > items.indexOf(item)) || pending()[0];
        leaveReview();
        summary();
        if (next) review(next);
    }

    async function save(item) {
        if (busy) return;
        const form = item.view.find("#invoice-form")[0];
        if (!form.reportValidity()) return;
        busy = true;
        setWait();
        const data = new FormData(form);
        data.set("batch", "1");
        const request = $.ajax({
            url: item.view.find(".invoice-batch-save").data("url"), type: "POST",
            data, contentType: false, processData: false, dataType: "html"
        });
        try {
            const html = await request;
            if (!request.getResponseHeader("X-Capsulae-Invoice-Id")) throw new Error();
            item.number = data.get("number").trim();
            item.tax_id = data.get("provider_tax_id").trim().toUpperCase();
            $("#invoice-list").html(html);
            refreshProjectTabCounts();
        } catch (xhr) {
            if (xhr.status === 400 && xhr.responseText.includes("invoice-batch-save")) {
                item.view.remove();
                mount(item, xhr.responseText);
            } else {
                showError(xhr.status === 409 ? xhr.responseText : "No se pudo confirmar el guardado. Comprueba el listado antes de reintentar.");
            }
            return;
        } finally {
            busy = false;
            unsetWait();
        }
        advance(item, "saved");
    }

    async function reanalyze(item) {
        if (busy || !window.confirm("¿Reanalizar esta factura y reemplazar los datos del formulario?")) return;
        busy = true;
        setWait();
        try {
            const result = await $.ajax({
                url: item.view.find("#invoice-import-reanalyze").data("url"), type: "POST",
                data: {batch: "1", csrfmiddlewaretoken: csrf}, dataType: "json"
            });
            Object.assign(item, result);
            item.view.remove();
            item.view = null;
            current = null;
            summary();
        } catch (xhr) {
            showError(getAjaxErrorMessage(xhr));
            return;
        } finally {
            busy = false;
            unsetWait();
        }
        review(item);
    }

    modal.off("hide.bs.modal.invoicePending .invoiceBatch")
        .on("hide.bs.modal.invoiceBatch", event => {
            if (phase === "select") return;
            if (busy && phase !== "analyze") {
                event.preventDefault();
            } else if ((busy || pending().length) &&
                !window.confirm("¿Cerrar el lote? Se perderán los cambios pendientes y se detendrá la cola. Las facturas guardadas se conservarán.")) {
                event.preventDefault();
            } else {
                closed = true;
            }
        })
        .one("hidden.bs.modal.invoiceBatch", () => {
            closed = true;
            modal.off(".invoiceBatch");
            items.forEach(item => item.view?.remove());
            items.length = 0;
        });

    return {
        add, singleFile,
        clear() { items.length = 0; renderSelection(); },
        replace() {
            const picker = input[0].cloneNode();
            picker.removeAttribute("id");
            picker.onchange = () => add(Array.from(picker.files), true);
            picker.click();
        },
        start() {
            if (busy || checking || closed) return true;
            if (phase === "summary") {
                if (pending().length) review(pending()[0]);
                else modal.modal("hide");
            } else if (singleFile()) {
                return false;
            } else if (count("ready")) {
                analyze(items.filter(item => item.state === "ready"));
            }
            return true;
        }
    };
}
