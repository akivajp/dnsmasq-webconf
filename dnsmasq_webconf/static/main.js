// global variables
// system_hosts / leases / config / read_only / refresh_interval are
// embedded beforehand by the page's inline script.
// A var declaration with an initializer here would overwrite them and
// leave every table empty, so initialize only when undefined
if (typeof system_hosts === 'undefined') { system_hosts = []; }
if (typeof leases === 'undefined') { leases = []; }
if (typeof config === 'undefined') { config = {}; }
if (typeof read_only === 'undefined') { read_only = false; }
if (typeof refresh_interval === 'undefined') { refresh_interval = 0; }
var hide_commented = false;
// Contents of the Filters search box (lowercased). Empty string means no filtering
var filter_text = '';
// Flag to suppress the leave-page warning during the auto-reload after a successful save
var saving = false;
var leased_addr_set = new Set();
// Identifies an entry within this page. Line numbers cannot: moving an entry
// swaps them, and entries not saved yet do not have one
var last_uid = 0;

var RE_MAC = /^([0-9a-f]{1,2}-)?([0-9a-f]{1,2}|\*)(:([0-9a-f]{1,2}|\*)){5}$/i;
var RE_LEASE_TIME = /^([0-9]+[smhdw]?|infinite)$/i;
var RE_HOST_NAME = /^[a-z0-9][-_a-z0-9]*(\.[-_a-z0-9]+)*$/i;

// If a target file does not exist, the server embeds null.
// Normalize to empty shapes here so later code does not dereference null.
function normalize_globals() {
    if (!config) { config = {}; }
    if (!Array.isArray(config.hosts)) { config.hosts = []; }
    if (!Array.isArray(config.ignored_hosts)) { config.ignored_hosts = []; }
    if (typeof config.num_lines !== 'number') { config.num_lines = 0; }
    if (!Array.isArray(system_hosts)) { system_hosts = []; }
    if (!Array.isArray(leases)) { leases = []; }
    config.hosts.concat(config.ignored_hosts).forEach(function (host) {
        host.uid = ++last_uid;
    });
}

function is_ipv4(text) {
    return /^\d{1,3}(\.\d{1,3}){3}$/.test(text) && text.split('.').every(function (part) {
        return Number(part) <= 255;
    });
}

// Look for values dnsmasq would reject. One such line keeps dnsmasq from starting.
// Returns a list of {host, key, message}; disabled and deleted entries are skipped
function find_problems() {
    var problems = [];
    var by_addr = {};
    config.hosts.concat(config.ignored_hosts).forEach(function (host) {
        if (host.delete || host.valid === false) { return; }
        function report(key, message) {
            problems.push({host: host, key: key, message: message});
        }
        (host.mac || []).forEach(function (mac) {
            if (!RE_MAC.test(mac)) { report('mac', 'Not a MAC address: ' + mac); }
        });
        if (host.name && !RE_HOST_NAME.test(host.name)) {
            report('name', 'Not a valid host name');
        }
        if (host.lease && !RE_LEASE_TIME.test(host.lease)) {
            report('lease', 'Use e.g. 45m, 12h, 1w or infinite');
        }
        if (host.addr && !is_ipv4(host.addr)) {
            report('addr', 'Not an IPv4 address');
        } else if (host.addr) {
            (by_addr[host.addr] = by_addr[host.addr] || []).push(host);
        }
    });
    Object.keys(by_addr).forEach(function (addr) {
        if (by_addr[addr].length < 2) { return; }
        by_addr[addr].forEach(function (host) {
            problems.push({host: host, key: 'addr', message: 'Used by more than one entry'});
        });
    });
    return problems;
}

function compare(a, b) {
    if (a < b) { return -1; }
    else if (a > b) { return 1; }
    else { return 0; }
}

function to_safe(val) {
    if (val === undefined) { return ""; }
    if (String(val).match(/^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$/)) {
        // IP Address-Like
        var fields = [];
        for (var field of String(val).split('.')) {
            fields.push(field.padStart(3, '0'));
        }
        return fields.join('.');
    }
    return val;
}

function compare_by_key(key, ascend = true) {
    return function (a, b) {
        var c = compare(to_safe(a[key]), to_safe(b[key]));
        return ascend ? c : -c;
    }
}

// Filter entries by the search box contents. Matches hostname, IP, MAC and
// comment (names for the hosts table). Case-insensitive substring match
function match_filter(host) {
    // Always show an entry that was just added, or it would seem to vanish
    if (!filter_text || host.is_new) { return true; }
    var fields = [host.name, host.addr, host.comment, host.mac, host.names];
    var haystack = fields.join(' ').toLowerCase();
    return haystack.indexOf(filter_text) !== -1;
}

// Whether an entry is shown in its table. Leases and system hosts have no
// "valid" field, so compare with false instead of testing for truth
function is_visible(host) {
    if (host.delete) { return false; }
    if (hide_commented && host.valid === false) { return false; }
    return match_filter(host);
}

function swap_field(host1, host2, key) {
    var tmp;
    tmp = host1[key];
    host1[key] = host2[key];
    host2[key] = tmp;
}

// Swap an entry with the one shown above (offset -1) or below (offset 1) it.
// Returns whether anything was moved
function move_order(hosts, uid, offset) {
    var shown = hosts.filter(is_visible).sort(compare_by_key('num'));
    var index = shown.findIndex(function (host) { return host.uid === uid; });
    var host1 = shown[index];
    var host2 = shown[index + offset];
    if (!host1 || !host2) { return false; }
    swap_field(host1, host2, 'appended');
    swap_field(host1, host2, 'line');
    swap_field(host1, host2, 'line_num');
    swap_field(host1, host2, 'num');
    host1.changed = true;
    host2.changed = true;
    // Tells the server to write both or neither: each one overwrites the other's line
    host1.moved = true;
    host2.moved = true;
    return true;
}

$(function () {
    normalize_globals();

    function increment_num_lines() {
        config.num_lines++;
        return config.num_lines;
    }

    // Show the save result to the user (previously success/failure was not shown)
    // reload_failed: offer to run the reload command again
    function show_status(level, title, details, reload_failed) {
        var tag_alert = $('<div class="alert">')
            .addClass('alert-' + level)
            .append($('<strong>').text(title));
        if (details && details.length) {
            var tag_list = $('<ul class="mb-0 mt-2">');
            details.forEach(function (line) {
                // Do not trust the server response either; insert it as a text node
                $('<li>').text(line).appendTo(tag_list);
            });
            tag_alert.append(tag_list);
        }
        if (reload_failed) { tag_alert.append(reload_button(show_status)); }
        $('#save-status').empty().append(tag_alert);
        // The Save buttons may be far down the page
        $('#save-status')[0].scrollIntoView({block: 'nearest'});
    }

    // Keep a message across the reload that follows a successful save
    function flash_status(level, title, details, reload_failed) {
        try {
            sessionStorage.setItem('flash', JSON.stringify([level, title, details, reload_failed]));
        } catch (e) { /* storage is unavailable; the message is just not shown */ }
    }
    function show_flash() {
        try {
            var flash = JSON.parse(sessionStorage.getItem('flash'));
            sessionStorage.removeItem('flash');
            if (flash) { show_status(flash[0], flash[1], flash[2], flash[3]); }
        } catch (e) { /* as above */ }
    }

    function enable_save() {
        $('.save-hosts').prop('disabled', false);
    }

    function all_hosts() {
        return config.hosts.concat(config.ignored_hosts);
    }

    function find_by_uid(hosts, uid) {
        return hosts.find(function (host) { return host.uid === uid; });
    }

    // How each MAC is already handled by the config, to not offer it again
    function reserved_macs() {
        var macs = new Map();
        all_hosts().forEach(function (host) {
            if (host.delete) { return; }
            (host.mac || []).forEach(function (mac) {
                // The config may hold upper-case MACs; the lease file never does
                macs.set(mac.toLowerCase(), host.ignore ? 'Ignored' : 'Reserved');
            });
        });
        return macs;
    }

    // Add an entry to the config table of the given id and redraw it
    function add_entry(table_id, fields) {
        var hosts = table_id == 'ignored-hosts' ? config.ignored_hosts : config.hosts;
        var host = Object.assign({
            uid: ++last_uid,
            line_num: increment_num_lines(),
            num: Math.max(0, ...hosts.map(function (h) { return h.num; })) + 1,
            valid: true,
            mac: [],
            extra: [],
            appended: true,
            // Unlike "appended", this stays with the entry when it is moved
            is_new: true,
        }, fields);
        if (table_id == 'ignored-hosts') { host.ignore = true; }
        hosts.push(host);
        update_hosts(table_id);
        return host;
    }
    // Reserve or ignore the device of a lease
    function add_from_lease(table_id, num) {
        // Look it up by number: sorting the table reorders the array
        var lease = leases.find(function (l) { return l.num === num; });
        if (!lease) { return; }
        // dnsmasq writes "*" for a device that did not send a name
        var name = lease.name === '*' ? '' : lease.name;
        var fields = {mac: [lease.mac], comment: name, changed: true};
        if (table_id == 'dhcp-hosts') {
            fields.addr = lease.addr;
            fields.name = name;
        }
        add_entry(table_id, fields);
        enable_save();
        update_hosts('dhcp-leases');
    }
    function add_static(e) {
        add_from_lease('dhcp-hosts', $(e.currentTarget).data('num'));
    }
    function add_ignore(e) {
        add_from_lease('ignored-hosts', $(e.currentTarget).data('num'));
    }
    function delete_host(e) {
        var uid = $(e.currentTarget).data('uid');
        var host = find_by_uid(all_hosts(), uid);
        var label = host.name || (host.mac || [])[0] || 'this entry';
        if (!window.confirm('Delete ' + label + '?')) { return; }
        if (host.is_new && host.appended) {
            // Never saved, so there is no line to comment out
            remove_entries(function (h) { return h === host; });
        } else {
            host.delete = true;
            host.changed = true;
            enable_save();
        }
        update_hosts('dhcp-hosts');
        update_hosts('ignored-hosts');
        update_hosts('dhcp-leases');
    }
    function remove_entries(match) {
        function keep(host) { return !match(host); }
        config.hosts = config.hosts.filter(keep);
        config.ignored_hosts = config.ignored_hosts.filter(keep);
    }
    function on_change(e) {
        var tag_change = $(e.currentTarget);
        var uid = tag_change.data('uid');
        var key = tag_change.data('key');
        var val = tag_change.val().trim();
        if (tag_change.prop("tagName") == "TEXTAREA") {
            // One item per line; clearing the box means no items, not one blank item
            val = val.split('\n').map(function (item) { return item.trim(); })
                .filter(Boolean);
        } else if (key == "valid") {
            val = tag_change.prop("checked");
        }
        var host = find_by_uid(all_hosts(), uid);
        host[key] = val;
        host.changed = true;
        enable_save();
        if (key == "valid") {
            // Switches the row between inputs and plain text
            var table_id = tag_change.closest('table').attr('id');
            update_hosts(table_id);
            $('#' + table_id + ' input[type=checkbox]').filter(function () {
                return $(this).data('uid') === uid;
            }).focus();
        } else {
            // Do not redraw the table here: that would replace the input the
            // user is moving to, and swallow the click or Tab that left this one
            mark_problems();
        }
    }
    // Mark the inputs with values dnsmasq would reject
    function mark_problems() {
        var problems = find_problems();
        $('.edit-host.form-control').each(function (i, e) {
            var tag_input = $(e);
            var messages = problems.filter(function (p) {
                return p.host.uid === tag_input.data('uid') && p.key === tag_input.data('key');
            }).map(function (p) { return p.message; });
            tag_input.toggleClass('is-invalid', messages.length > 0);
            tag_input.attr('aria-invalid', messages.length > 0 ? 'true' : null);
            tag_input.siblings('.invalid-feedback').remove();
            if (messages.length) {
                $('<div class="invalid-feedback">').text(messages.join('; '))
                    .insertAfter(tag_input);
            }
        });
    }
    function on_keydown(e) {
        var target = $(e.currentTarget);
        //console.log(e.keyCode);
        switch(e.keyCode) {
            case 13: // enter
                var num_lines = target.val().split('\n').length;
                target.attr('rows', num_lines+1);
                break;
        }
        return true;
    }
    function move_host(e) {
        var target = $(e.currentTarget);
        var table_id = target.closest('table').attr('id');
        var uid = target.data('uid');
        var offset = target.data('offset');
        var hosts = table_id == 'ignored-hosts' ? config.ignored_hosts : config.hosts;
        if (!move_order(hosts, uid, offset)) { return; }
        update_hosts(table_id, 'num', true);
        show_sort_order($('#' + table_id), 'num', true);
        enable_save();
        // Keep the focus on the button, so it can be pressed repeatedly
        $('#' + table_id + ' .move').filter(function () {
            return $(this).data('uid') === uid && $(this).data('offset') === offset;
        }).focus();
    }

    function update_hosts(table_id, sort_key = null, ascend = null) {
        var hosts = [];
        var tag_table = $('#' + table_id);
        //console.log(hosts_table);
        var tag_thead = tag_table.find('thead');
        //console.log(hosts_thead);
        var tag_tbody = tag_table.find('tbody');
        //console.log(hosts_tbody);
        tag_tbody.empty();
        if (table_id == 'dhcp-hosts') {
            if (config && config.hosts) { hosts = config.hosts; }
        } else if (table_id == 'ignored-hosts') {
            if (config && config.ignored_hosts) { hosts = config.ignored_hosts; } 
        } else if (table_id == 'system-hosts') {
            if (system_hosts) { hosts = system_hosts; }
        } else if (table_id == 'dhcp-leases') {
            if (leases) { hosts = leases; }
        }
        if (sort_key === null) {
            sort_key = tag_table.data('sort-key');
            ascend = tag_table.data('sort-ascend');
        }
        if (sort_key) {
            hosts.sort(compare_by_key(sort_key, ascend));
            tag_table.data('sort-key', sort_key);
            tag_table.data('sort-ascend', ascend);
        }
        var macs = table_id == 'dhcp-leases' ? reserved_macs() : null;
        hosts.filter(is_visible).forEach(function (host) {
            var tag_tr = $('<tr>').appendTo(tag_tbody);
            if (host.valid === false) {
                tag_tr.addClass("table-secondary");
            }
            tag_thead.find('[data-key]').each(function (i, e) {
                var key = $(e).data('key');
                var label = $(e).text();
                var editable = $(e).data('editable') && !read_only;
                var val = host[key];
                var tag_td = $('<td class="align-middle">').appendTo(tag_tr);
                // Column key for per-column styles (input min-widths, #17)
                tag_td.attr('data-key', key);
                // Identify the entry on whatever control the cell holds
                function bind(tag_control) {
                    return tag_control.data('uid', host.uid).data('key', key)
                        .attr('aria-label', label);
                }
                if (key == 'control') {
                    tag_td.addClass('text-nowrap');
                    var state = macs.get(String(host.mac).toLowerCase());
                    if (state) {
                        tag_td.append($('<span class="badge badge-secondary">').text(state));
                    } else if (RE_MAC.test(host.mac)) {
                        // DHCPv6 leases have no MAC, and cannot be reserved here
                        $('<button type="button" class="add-static btn btn-sm btn-primary mr-1">')
                            .text('Add Static').data('num', host.num)
                            .click(add_static).appendTo(tag_td);
                        $('<button type="button" class="add-ignore btn btn-sm btn-outline-danger">')
                            .text('Ignore').data('num', host.num)
                            .click(add_ignore).appendTo(tag_td);
                    }
                } else if (key == 'move') {
                    tag_td.addClass('text-nowrap');
                    [[-1, '↑', 'Move up'], [1, '↓', 'Move down']].forEach(function (move) {
                        $('<button type="button" class="move btn btn-sm btn-outline-secondary mr-1">')
                            .text(move[1])
                            .attr({title: move[2], 'aria-label': move[2]})
                            .data('uid', host.uid).data('offset', move[0])
                            .click(move_host).appendTo(tag_td);
                    });
                    $('<button type="button" class="delete-host btn btn-sm btn-outline-danger">')
                        .text('Delete').data('uid', host.uid)
                        .click(delete_host).appendTo(tag_td);
                } else if (key == 'valid') {
                    bind($('<input class="edit-host" type="checkbox">'))
                        .prop('checked', val).prop('disabled', !editable)
                        .appendTo(tag_td);
                } else if (editable && host.valid) {
                    if (Array.isArray(val)) {
                        bind($('<textarea class="edit-host form-control form-control-sm">'))
                            .attr('rows', Math.max(1, val.length))
                            .val(val.join('\n')).appendTo(tag_td);
                    } else {
                        bind($('<input class="edit-host form-control form-control-sm">'))
                            .val(val).appendTo(tag_td);
                    }
                } else {
                    // Values from the config/lease files are untrusted input, so
                    // append them as text nodes instead of parsing as HTML via .html()
                    [].concat(val === undefined ? '' : val).forEach(function (item, i) {
                        if (i > 0) { tag_td.append($('<br>')); }
                        tag_td.append(document.createTextNode(String(item)));
                    });
                    if (key == 'num' && table_id != 'dhcp-leases'
                            && leased_addr_set.has(host.addr)) {
                        tag_td.addClass('table-success').attr('title', 'Address currently leased');
                    }
                }
            });
        });
        if (!tag_tbody.children().length) {
            $('<td class="text-muted text-center">')
                .attr('colspan', tag_thead.find('th').length)
                .text(hosts.length ? 'No matching entries' : 'No entries')
                .appendTo($('<tr class="empty-row">').appendTo(tag_tbody));
        }
        mark_problems();
    }
    // Show the sort direction in the header of the sorted column
    function show_sort_order(tag_table, key, ascend) {
        tag_table.find('.sort-order').remove();
        tag_table.find('th').removeAttr('aria-sort');
        tag_table.find('.sort-button').each(function (i, e) {
            var tag_button = $(e);
            var active = tag_button.data('key') === key;
            // Pressing the sorted column again reverses it
            tag_button.data('ascend', active ? !ascend : true);
            if (!active) { return; }
            tag_button.append($('<span class="sort-order" aria-hidden="true">')
                .text(ascend ? ' ▲' : ' ▼'));
            tag_button.closest('th').attr('aria-sort', ascend ? 'ascending' : 'descending');
        });
    }
    $('.sort-button').click(function (e) {
        var tag_button = $(e.currentTarget);
        var tag_table = tag_button.closest('table');
        var key = tag_button.data('key');
        var ascend = tag_button.data('ascend') !== false;
        update_hosts(tag_table.attr('id'), key, ascend);
        show_sort_order(tag_table, key, ascend);
    });
    $('#hide-commented').change(function (e) {
        var tag_check = $(e.currentTarget);
        var checked = tag_check.prop('checked');
        hide_commented = checked;
        // Disabled entries also exist in ignored-hosts, so apply to both
        update_hosts('dhcp-hosts');
        update_hosts('ignored-hosts');
    });
    $('#filter-text').on('input', function (e) {
        filter_text = $(e.currentTarget).val().trim().toLowerCase();
        // Apply the same filter to all four tables
        update_hosts('dhcp-hosts');
        update_hosts('dhcp-leases');
        update_hosts('ignored-hosts');
        update_hosts('system-hosts');
    });
    $('.add-host').click(function (e) {
        var table_id = $(e.currentTarget).data('target');
        var host = add_entry(table_id, {});
        // Start typing right away
        $('#' + table_id + ' .edit-host.form-control').filter(function () {
            return $(this).data('uid') === host.uid;
        }).first().focus();
    });

    // Mark what was written as saved, so that saving again after a partial
    // failure does not append the same entries a second time
    function mark_saved(targets, report) {
        report.forEach(function (r, i) {
            if (r.status !== 'appended' && r.status !== 'updated') { return; }
            Object.assign(targets[i], {
                line: r.line, line_num: r.line_num,
                changed: false, appended: false, moved: false, is_new: false,
            });
        });
        remove_entries(function (h) { return h.delete && !h.changed; });
        ['dhcp-hosts', 'ignored-hosts', 'dhcp-leases'].forEach(function (table_id) {
            update_hosts(table_id);
        });
    }
    // The server answers errors as {"error": "..."}
    function error_detail(xhr) {
        if (xhr.responseJSON && xhr.responseJSON.error) { return xhr.responseJSON.error; }
        return xhr.status ? '' : 'The server could not be reached.';
    }
    $('.save-hosts').click(function () {
        function changed(host) { return host.changed; }
        // The report from the server lists the entries in this order
        var hosts = config.hosts.filter(changed);
        var ignored_hosts = config.ignored_hosts.filter(changed);
        var targets = hosts.concat(ignored_hosts);
        var problems = find_problems().filter(function (p) { return p.host.changed; });
        if (problems.length) {
            var summary = problems.map(function (p) {
                return '- ' + (p.host.name || (p.host.mac || [])[0] || p.host.addr)
                    + ': ' + p.message;
            });
            if (!window.confirm(
                'dnsmasq may not start with these values:\n' + summary.join('\n')
                    + '\n\nSave anyway?')) {
                return;
            }
        }
        $('.save-hosts').prop('disabled', true);
        $.ajax({
            type: "POST",
            url: "/api/save",
            data: JSON.stringify({
                hosts: hosts,
                ignored_hosts: ignored_hosts,
                // Confirmed above. The server refuses other duplicates, which stem
                // from entries added by someone else since this page was loaded
                known_duplicates: problems.filter(function (p) {
                    return p.key === 'addr';
                }).map(function (p) { return p.host.addr; }),
            }),
            contentType: "application/json;charset=UTF-8",
            success: function (result) {
                var report = result.report || [];
                var failed = report.filter(function (r) {
                    return r.status !== 'appended' && r.status !== 'updated';
                });
                if (result.status === 'REJECTED') {
                    // Validation (dnsmasq --test etc.) failed. The file was
                    // not modified, so keep the edits and let the user fix them
                    var output = (result.validation && result.validation.output) || '';
                    show_status(
                        'danger',
                        'Pre-save validation failed — the file was not modified:',
                        [output, 'Fix the entries and save again.']
                    );
                    enable_save();
                    return;
                }
                var details = [];
                if (result.reload && result.reload.returncode !== 0) {
                    details.push('The reload command failed, so dnsmasq may still use '
                        + 'the old settings: ' + (result.reload.output || 'no output'));
                }
                var saved = 'Saved ' + result.applied
                    + (result.applied === 1 ? ' entry' : ' entries');
                if (failed.length === 0) {
                    flash_status(details.length ? 'warning' : 'success', saved + '.', details,
                        details.length > 0);
                    // Appending shifts line numbers, so always reload after saving.
                    // Suppress the leave-page warning for this reload
                    saving = true;
                    window.location.reload();
                    return;
                }
                // Conflicting lines were not written, so keep the changed state for re-editing
                mark_saved(targets, report);
                show_status(
                    'warning',
                    saved + ', but ' + failed.length + ' could not be saved:',
                    failed.map(function (r) {
                        return r.host + (r.line_num ? ' (line ' + r.line_num + ')' : '')
                            + ': ' + r.message;
                    }).concat(details),
                    details.length > 0
                );
                $('<button type="button" class="btn btn-sm btn-outline-secondary mt-2">')
                    .text('Reload and Discard My Edits')
                    .click(function () {
                        saving = true;
                        window.location.reload();
                    })
                    .appendTo('#save-status .alert');
                enable_save();
            },
            error: function (xhr) {
                show_status(
                    'danger', 'Save failed (HTTP ' + xhr.status + ')',
                    [error_detail(xhr)].filter(Boolean)
                );
                enable_save();
            },
        });
    });
    // Periodically re-fetch the lease list. The editable config tables
    // may have unsaved changes, so only the read-only lease list is replaced
    function refresh_leases() {
        $.getJSON('/api/leases', function (data) {
            if (!Array.isArray(data)) { return; }
            leases = data;
            leased_addr_set = new Set(leases.map(function (h) { return h.addr; }));
            update_hosts('dhcp-leases');
        });
    }
    if (refresh_interval > 0) {
        setInterval(refresh_leases, refresh_interval * 1000);
    }

    $(document).on('change', '.edit-host', on_change);
    $(document).on('keydown', 'textarea', on_keydown);
    for (var host of leases) {
      leased_addr_set.add(host.addr);
    }
    // Warn on leaving the page only when there are unsaved changes
    // (any edit/add/delete mark). Not shown during the auto-reload after saving
    window.addEventListener('beforeunload', function (e) {
        if (saving) { return; }
        var dirty = all_hosts().some(function (h) {
            return h.changed || h.appended || h.delete;
        });
        if (!dirty) { return; }
        e.preventDefault();
        e.returnValue = '';
    });
    update_hosts('dhcp-hosts');
    update_hosts('ignored-hosts');
    update_hosts('system-hosts');
    update_hosts('dhcp-leases');
    show_flash();
});

