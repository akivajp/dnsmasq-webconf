// Shared by the main page and the text editor.
// Button to run the reload command again after it failed. Saving again is no way
// to do that, as the command only runs if something was changed.
// show(level, title, details, failed) displays the outcome
function reload_button(show) {
    return $('<button type="button" class="retry-reload btn btn-sm btn-outline-secondary mt-2 mr-1">')
        .text('Run the Reload Command Again')
        .click(function (e) {
            var tag_button = $(e.currentTarget).prop('disabled', true);
            $.ajax({type: 'POST', url: '/api/reload', dataType: 'json'}).done(function (result) {
                if (result.reload.returncode === 0) {
                    show('success', 'The reload command succeeded.', [], false);
                } else {
                    show('warning', 'The reload command failed again.',
                        [result.reload.output || 'no output'], true);
                }
            }).fail(function (xhr) {
                tag_button.prop('disabled', false);
                show('danger', 'The reload command could not be run.',
                    [(xhr.responseJSON && xhr.responseJSON.error)
                        || 'The server could not be reached.'], true);
            });
        });
}
