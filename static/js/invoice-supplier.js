// Each review owns its selector and draft, including while detached for batch navigation.
function setupInvoiceSupplier(form, taxIds) {
    const root = form.closest(".project-modal");
    const select = form.find('[name="supplier"]');
    const taxId = form.find('[name="provider_tax_id"]');
    const card = root.find("#invoice-supplier-match");
    const proposal = card.find(".invoice-supplier-proposal");
    const selected = card.find(".invoice-supplier-selected");
    const editor = card.find("#invoice-supplier-form");
    const create = card.find(".invoice-supplier-create");
    const errors = editor.find(".invoice-supplier-errors");
    const extractedNif = card.attr("data-tax-id");
    const extractedName = card.attr("data-name");
    let manual = false;
    let submitting = false;

    function edit(open) {
        editor.prop("hidden", !open);
        proposal.find(".invoice-supplier-preview, > .invoice-supplier-actions").prop("hidden", open);
        create.attr("aria-expanded", String(open));
        if (open) editor.find('[name="name"]').trigger("focus");
    }

    function showSelection(created) {
        const id = select.val();
        selected.empty().prop("hidden", !id);
        proposal.prop("hidden", !!id);
        if (!id) return;
        edit(false);
        const name = select.find(":selected").text();
        $("<strong>").text(created ? "Proveedor creado y vinculado" : "Proveedor seleccionado").appendTo(selected);
        $("<p>").text(name + " · " + taxIds[id]).appendTo(selected);
        if (extractedName && extractedName.toLowerCase() !== name.toLowerCase()) {
            $("<p>", {class: "invoice-import-alert invoice-import-alert-warning"})
                .text("La factura indica otra razón social: " + extractedName + ". Comprueba el proveedor.").appendTo(selected);
        }
        $("<button>", {type: "button", class: "project-btn project-btn-ghost", text: "Cambiar proveedor"})
            .on("click", () => select.trigger("focus")).appendTo(selected);
    }

    function register(supplier, link, created = false) {
        const id = String(supplier.id);
        if (!taxIds[id]) select.append(new Option(supplier.name, id));
        taxIds[id] = supplier.nif;
        if (link) {
            select.val(id);
            taxId.val(supplier.nif);
            showSelection(created);
        }
    }

    select.on("change.invoiceSupplier", () => {
        manual = true;
        if (select.val()) taxId.val(taxIds[select.val()]);
        showSelection(false);
    });
    if (!card.length) return;
    if (select.val()) showSelection(false);

    // Never replace a user's selection, corrected NIF or open supplier draft.
    taxId.on("input", () => { manual = true; });
    form.on("supplierAvailable", (event, supplier) => {
        const match = !manual && !select.val() && editor.prop("hidden") &&
            extractedNif === supplier.nif && taxId.val() === extractedNif;
        register(supplier, match);
    });
    card.find(".invoice-supplier-select").on("click", function() {
        select.val($(this).attr("data-supplier-id")).trigger("change");
    });
    card.find(".invoice-supplier-existing").on("click", () => select.trigger("focus"));
    create.on("click", () => {
        if (!editor.data("modified")) editor.find('[name="nif"]').val(taxId.val());
        edit(true);
    });
    editor.on("input", event => {
        editor.data("modified", true);
        if (event.target.name === "nif") errors.empty().prop("hidden", true);
    });
    editor.find(".invoice-supplier-cancel").on("click", () => {
        edit(false);
        create.trigger("focus");
    });

    function link(supplier, created) {
        manual = true;
        register(supplier, true, created);
        form.trigger("supplierLinked", [supplier, created]);
        const search = $("#s-supplier");
        if (search.length) {
            $.get(search.data("url"), {"s-supplier": search.val()}, html => {
                if (html.includes("supplier-list-card")) $("#supplier-list").html(html);
            }, "html");
        }
    }

    function showErrors(result) {
        const messages = result.errors || {};
        errors.text(result.error || "Revisa los datos del proveedor.").prop("hidden", false);
        editor.find(":input[name]").each(function() {
            if (!messages[this.name]) return;
            $(this).attr("aria-invalid", "true").siblings(".project-field-error")
                .text(messages[this.name].join(" ")).prop("hidden", false);
        });
        for (const supplier of result.matches || []) {
            $("<button>", {type: "button", class: "project-btn project-btn-ghost"})
                .text("Vincular con " + supplier.name + " · " + supplier.nif)
                .on("click", () => link(supplier, false)).appendTo(errors);
        }
        editor.find("[aria-invalid=true], .invoice-supplier-errors button").first().trigger("focus");
    }

    editor.on("submit", async event => {
        event.preventDefault();
        if (submitting) return;
        submitting = true;
        const data = editor.serialize();
        errors.empty().prop("hidden", true);
        editor.find(".project-field-error").empty().prop("hidden", true);
        editor.find("[aria-invalid]").removeAttr("aria-invalid");
        const controls = root.find(":input:enabled").prop("disabled", true);
        const modal = root.closest("#common-modal");
        const preventClose = event => event.preventDefault();
        modal.on("hide.bs.modal.supplierSaving", preventClose);
        const submit = editor.find("[type=submit]");
        const label = submit.text();
        submit.text("Creando…");
        try {
            const supplier = await $.ajax({url: editor.attr("action"), type: "POST", data, dataType: "json"});
            link(supplier, true);
        } catch (xhr) {
            controls.prop("disabled", false);
            showErrors(xhr.responseJSON || {error: "No se pudo crear el proveedor. Vuelve a intentarlo."});
        } finally {
            modal.off("hide.bs.modal.supplierSaving", preventClose);
            controls.prop("disabled", false);
            submit.text(label);
            submitting = false;
        }
    });
}
