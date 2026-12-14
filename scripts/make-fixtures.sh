#!/bin/bash
# scripts/make-fixtures.sh
#
# This script documents how the test fixtures were generated.
# The fixtures are committed to the repository; this script is for documentation
# and regeneration purposes only.
#
# Run this script from the repository root to regenerate fixtures if needed.

set -euo pipefail

echo "Generating test fixtures for Asbru/PAC 4.x importer..."

# Ensure we're in the right directory
cd "$(dirname "$0")/.."

# Create fixtures directory
mkdir -p tests/fixtures

# -----------------------------------------------------------------------------
# asbru-min.yml: Minimal valid Asbru config
# -----------------------------------------------------------------------------
cat > tests/fixtures/asbru-min.yml << 'EOF'
# Minimal valid Asbru config for testing
# Generated for P8-08 fixture testing

defaults:
  terminal font: "Monospace 10"
  terminal scrollback lines: 10000
  shell binary: "/bin/bash"
  shell options: "-login"
  auto accept key: 1
  close to tray: ""
  minimize to tray: ""
  open connections in tabs: 1
  tabs in main window: 1
  tabs position: top
  cursor shape: block
  use system proxy: 1
  use proxy: ""
  proxy ip: ""
  proxy port: 8080
  proxy user: ""
  proxy pass: ""
  global variables: {}
  sort groups first: 1

environments:
  group-root:
    _is_group: 1
    _protected: 0
    name: "Root"
    description: "Root group"
    parent: null
    expanded: 1
    position: 0

  conn-ssh:
    _is_group: 0
    _protected: 0
    name: "SSH Connection"
    description: "Test SSH connection"
    parent: "group-root"
    method: "SSH"
    ip: "example.com"
    port: 22
    user: "testuser"
    auth type: "password"
    pass: "53616c7465645f5f4e61bc00000000005c4aa135f78c9e29"
    public key: ""
    options: ""
    favourite: 0
    proxy ip: ""
    proxy port: 8080
    proxy user: ""
    proxy pass: ""
    pseudo jump: ""
    jump ip: ""
    jump port: 22
    jump user: ""
    jump pass: ""
    jump key: ""
    terminal options:
      audible bell: 0
      back color: '#000000000000'
      bold color: '#cc62cc62cc62'
      bold color like text: 1
      command prompt: '[#%\\$>]|\\:\\/\\s*$'
      cursor shape: block
      open in tab: 1
      password prompt: "([p|P]ass|[p|P]ass[w|W]or[d|t](\\s+for\\s+)*|[c|C]ontrase.a|Enter passphrase for key '.+')\\s*:\\s*$"
      tab back color: '#000000000000'
      terminal backspace: auto
      terminal character encoding: UTF-8
      terminal emulation: xterm
      terminal font: Monospace 10
      terminal scrollback lines: 10000
      terminal select words: \\.:_\\/-A-Za-z0-9
      terminal transparency: 0
      terminal window hsize: 800
      terminal window vsize: 600
      text color: '#cc62cc62cc62'
      timeout command: 60
      timeout connect: 40
      use personal settings: ''
      use tab back color: ''
      username prompt: '([l|L]ogin|[u|U]suario|([u|U]ser-?)*[n|N]ame.*|[u|U]ser)\\s*:\\s*$'
    favourite: 0
    connection options:
      randomSocksTunnel: ""
    description: ""
    embed: 0
    expect: []
    local after: []
    local before: []
    local connected: []
    log timestamp: ""
    mac: null
    macros: []
    method: SSH
    options: ""
    postpend command: ""
    prepend command: ""
    proxy ip: ""
    proxy pass: ""
    proxy port: 8080
    proxy user: ""
    pseudo jump: ""
    public key: ""
    quote command: ""
    quotepost command: ""
    remove control chars: ""
    save session logs: ""
    screenshots: []
    search pass on KPX: 0
    send slow: 0
    send string active: ""
    send string every: 60
    send string intro: 1
    send string only when idle: ""
    send string txt: ""
    session log pattern: "<UUID>_<NAME>_<DATE_Y><DATE_M><DATE_D>_<TIME_H><TIME_M><TIME_S>.txt"
    session logs amount: 10
    session logs folder: "/home/user/.config/pac/session_logs"
    startup launch: ""
    startup script: ""
    startup script name: sample1.pl
    use postpend command: ""
    use prepend command: ""
    use proxy: 0
    use sudo: ""
    user: "testuser"
    variables: []
    _is_group: 0
    _protected: 0
    parent: "group-root"
    position: 1
EOF

# -----------------------------------------------------------------------------
# asbru-blowfish.yml: Config with Blowfish-encrypted secrets
# -----------------------------------------------------------------------------
# Generate encrypted values using cryptography library
python3 << 'PYEOF'
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives import padding

key = b"12345678"
iv = b"12345678"

# Encrypt password "testpassword123"
cipher = Cipher(algorithms.Blowfish(key), modes.CBC(iv))
encryptor = cipher.encryptor()
padder = padding.PKCS7(64).padder()
password = b"testpassword123"
padded = padder.update(password) + padder.finalize()
ciphertext = encryptor.update(padded) + encryptor.finalize()
enc_password = ciphertext.hex()

# Encrypt passphrase "mysecretphrase"
cipher2 = Cipher(algorithms.Blowfish(key), modes.CBC(iv))
encryptor2 = cipher2.encryptor()
padder2 = padding.PKCS7(64).padder()
passphrase = b"mysecretphrase"
padded2 = padder2.update(passphrase) + padder2.finalize()
ciphertext2 = encryptor2.update(padded2) + encryptor2.finalize()
enc_passphrase = ciphertext2.hex()

print(f"ENC_PASSWORD={enc_password}")
print(f"ENC_PASSPHRASE={enc_passphrase}")
PYEOF

# Read the generated values
ENC_PASSWORD=$(python3 -c "
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives import padding
key = b'12345678'
iv = b'12345678'
cipher = Cipher(algorithms.Blowfish(key), modes.CBC(iv))
encryptor = cipher.encryptor()
padder = padding.PKCS7(64).padder()
password = b'testpassword123'
padded = padder.update(password) + padder.finalize()
ciphertext = encryptor.update(padded) + encryptor.finalize()
print(ciphertext.hex())
")

ENC_PASSPHRASE=$(python3 -c "
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives import padding
key = b'12345678'
iv = b'12345678'
cipher = Cipher(algorithms.Blowfish(key), modes.CBC(iv))
encryptor = cipher.encryptor()
padder = padding.PKCS7(64).padder()
passphrase = b'mysecretphrase'
padded = padder.update(passphrase) + padder.finalize()
ciphertext = encryptor.update(padded) + encryptor.finalize()
print(ciphertext.hex())
")

cat > tests/fixtures/asbru-blowfish.yml << EOF
# Asbru config with Blowfish-encrypted secrets for testing
# Generated for P8-08 fixture testing

defaults:
  terminal font: "Monospace 10"
  terminal scrollback lines: 10000
  shell binary: "/bin/bash"
  shell options: "-login"
  auto accept key: 1
  close to tray: ""
  minimize to tray: ""
  open connections in tabs: 1
  tabs in main window: 1
  tabs position: top
  cursor shape: block
  use system proxy: 1
  use proxy: ""
  proxy ip: ""
  proxy port: 8080
  proxy user: ""
  proxy pass: ""
  global variables: {}
  sort groups first: 1

environments:
  group-root:
    _is_group: 1
    _protected: 0
    name: "Root"
    description: "Root group"
    parent: null
    expanded: 1
    position: 0

  conn-ssh-encrypted:
    _is_group: 0
    _protected: 0
    name: "SSH with Encrypted Secrets"
    description: "SSH connection with Blowfish-encrypted password and passphrase"
    parent: "group-root"
    method: "SSH"
    ip: "encrypted.example.com"
    port: 22
    user: "encrypteduser"
    auth type: "password"
    pass: "$ENC_PASSWORD"
    public key: ""
    options: ""
    favourite: 0
    proxy ip: ""
    proxy port: 8080
    proxy user: ""
    proxy pass: ""
    pseudo jump: ""
    jump ip: ""
    jump port: 22
    jump user: ""
    jump pass: ""
    jump key: ""
    terminal options:
      audible bell: 0
      back color: '#000000000000'
      bold color: '#cc62cc62cc62'
      bold color like text: 1
      command prompt: '[#%\\$>]|\\:\\/\\s*$'
      cursor shape: block
      open in tab: 1
      password prompt: "([p|P]ass|[p|P]ass[w|W]or[d|t](\\\\s+for\\\\s+)*|[c|C]ontrase.a|Enter passphrase for key '.+')\\\\s*:\\\\s*\\\\$"
      tab back color: '#000000000000'
      terminal backspace: auto
      terminal character encoding: UTF-8
      terminal emulation: xterm
      terminal font: Monospace 10
      terminal scrollback lines: 10000
      terminal select words: \\.:_\\/-A-Za-z0-9
      terminal transparency: 0
      terminal window hsize: 800
      terminal window vsize: 600
      text color: '#cc62cc62cc62'
      timeout command: 60
      timeout connect: 40
      use personal settings: ''
      use tab back color: ''
      username prompt: '([l|L]ogin|[u|U]suario|([u|U]ser-?)*[n|N]ame.*|[u|U]ser)\s*:\s*\$'
    favourite: 0
    connection options:
      randomSocksTunnel: ""
    description: "SSH connection with Blowfish-encrypted password (testpassword123) and passphrase (mysecretphrase)"
    embed: 0
    expect: []
    local after: []
    local before: []
    local connected: []
    log timestamp: ""
    mac: null
    macros: []
    method: SSH
    options: ""
    postpend command: ""
    prepend command: ""
    proxy ip: ""
    proxy pass: ""
    proxy port: 8080
    proxy user: ""
    pseudo jump: ""
    public key: ""
    quote command: ""
    quotepost command: ""
    remove control chars: ""
    save session logs: ""
    screenshots: []
    search pass on KPX: 0
    send slow: 0
    send string active: ""
    send string every: 60
    send string intro: 1
    send string only when idle: ""
    send string txt: ""
    session log pattern: "<UUID>_<NAME>_<DATE_Y><DATE_M><DATE_D>_<TIME_H><TIME_M><TIME_S>.txt"
    session logs amount: 10
    session logs folder: "/home/user/.config/pac/session_logs"
    startup launch: ""
    startup script: ""
    startup script name: sample1.pl
    use postpend command: ""
    use prepend command: ""
    use proxy: 0
    use sudo: ""
    user: "encrypteduser"
    variables: []
    _is_group: 0
    _protected: 0
    parent: "group-root"
    position: 1
EOF

# -----------------------------------------------------------------------------
# asbru-weird.yml: Edge cases and weird configs
# -----------------------------------------------------------------------------
cat > tests/fixtures/asbru-weird.yml << 'EOF'
# Weird/edge case Asbru config for testing edge cases
# Generated for P8-08 fixture testing

defaults:
  terminal font: "Monospace 10"
  terminal scrollback lines: 10000
  shell binary: "/bin/bash"
  shell options: "-login"
  auto accept key: 1
  close to tray: ""
  minimize to tray: ""
  open connections in tabs: 1
  tabs in main window: 1
  tabs position: top
  cursor shape: block
  use system proxy: 1
  use proxy: ""
  proxy ip: ""
  proxy port: 8080
  proxy user: ""
  proxy pass: ""
  global variables:
    GLOBAL_VAR: "global_value"
    EMPTY_VAR: ""
  sort groups first: 1

environments:
  # Group with no parent (orphan)
  orphan-group:
    _is_group: 1
    _protected: 0
    name: "Orphan Group"
    description: "Group with no parent"
    parent: "non-existent-parent"
    expanded: 1
    position: 0

  # Connection with duplicate UUID (simulated by having same legacy ID)
  conn-duplicate-1:
    _is_group: 0
    _protected: 0
    name: "Duplicate UUID 1"
    description: "First connection with duplicate UUID"
    parent: "orphan-group"
    method: "SSH"
    ip: "dup1.example.com"
    port: 22
    user: "user1"
    auth type: "password"
    pass: "pass1"
    position: 1

  conn-duplicate-2:
    _is_group: 0
    _protected: 0
    name: "Duplicate UUID 2"
    description: "Second connection with same UUID as first"
    parent: "orphan-group"
    method: "SSH"
    ip: "dup2.example.com"
    port: 22
    user: "user2"
    auth type: "password"
    pass: "pass2"
    position: 2

  # Connection with missing parent reference
  conn-missing-parent:
    _is_group: 0
    _protected: 0
    name: "Missing Parent"
    description: "Connection referencing non-existent parent"
    parent: "non-existent-group"
    method: "SSH"
    ip: "missing.example.com"
    port: 22
    user: "testuser"
    auth type: "password"
    pass: "testpass"
    method: SSH
    _is_group: 0
    _protected: 0
    name: "Missing Parent"
    parent: "non-existent-group"
    position: 3

  # Connection with unknown type
  conn-unknown-type:
    _is_group: 0
    _protected: 0
    name: "Unknown Type"
    description: "Connection with unknown method type"
    parent: "orphan-group"
    method: "UNKNOWN_TYPE"
    ip: "unknown.example.com"
    port: 22
    user: "testuser"
    auth type: "password"
    pass: "testpass"
    method: UNKNOWN_TYPE
    _is_group: 0
    _protected: 0
    name: "Unknown Type"
    parent: "orphan-group"
    position: 4

  # Connection with non-dict variables
  conn-nondict-vars:
    _is_group: 0
    _protected: 0
    name: "Non-dict Variables"
    description: "Connection with non-dict variables format"
    parent: "orphan-group"
    method: "SSH"
    ip: "nondict.example.com"
    port: 22
    user: "testuser"
    auth type: "password"
    pass: "testpass"
    variables: "this-is-a-string-not-a-dict"
    method: SSH
    _is_group: 0
    _protected: 0
    name: "Non-dict Variables"
    parent: "orphan-group"
    position: 5

  # Connection with numeric name
  "12345":
    _is_group: 0
    _protected: 0
    name: "12345"
    description: "Connection with numeric name"
    parent: "orphan-group"
    method: "SSH"
    ip: "numeric.example.com"
    port: 22
    user: "testuser"
    auth type: "password"
    pass: "testpass"
    method: SSH
    _is_group: 0
    _protected: 0
    name: "12345"
    parent: "orphan-group"
    position: 6

  # Connection with unicode name
  conn-unicode:
    _is_group: 0
    _protected: 0
    name: "测试连接 🚀"
    description: "Connection with unicode name: 测试 连接 🚀"
    parent: "orphan-group"
    method: "SSH"
    ip: "unicode.example.com"
    port: 22
    user: "用户"
    auth type: "password"
    pass: "密码123"
    method: SSH
    _is_group: 0
    _protected: 0
    name: "测试连接 🚀"
    parent: "orphan-group"
    position: 7

  # Connection with very long name
  conn-very-long-name:
    _is_group: 0
    _protected: 0
    name: "This is a very long connection name that exceeds typical length limits and should be handled gracefully by the importer without any issues or truncation problems whatsoever"
    description: "Connection with extremely long name that might cause issues in UI or storage"
    parent: "orphan-group"
    method: "SSH"
    ip: "longname.example.com"
    port: 22
    user: "testuser"
    auth type: "password"
    pass: "testpass"
    method: SSH
    _is_group: 0
    _protected: 0
    name: "This is a very long connection name that exceeds typical length limits and should be handled gracefully by the importer without any issues or truncation problems whatsoever"
    parent: "orphan-group"
    position: 8

  # Connection with invalid auth type
  conn-invalid-auth:
    _is_group: 0
    _protected: 0
    name: "Invalid Auth Type"
    description: "Connection with invalid auth type"
    parent: "orphan-group"
    method: "SSH"
    ip: "invalid-auth.example.com"
    port: 22
    user: "testuser"
    auth type: "INVALID_AUTH_TYPE"
    pass: "testpass"
    method: SSH
    _is_group: 0
    _protected: 0
    name: "Invalid Auth Type"
    parent: "orphan-group"
    position: 9

  # Connection with malformed options string
  conn-malformed-options:
    _is_group: 0
    _protected: 0
    name: "Malformed Options"
    description: "Connection with malformed options string"
    parent: "orphan-group"
    method: "SSH"
    ip: "malformed.example.com"
    port: 22
    user: "testuser"
    auth type: "password"
    pass: "testpass"
    options: "unmatched \" quote and trailing"
    method: SSH
    _is_group: 0
    _protected: 0
    name: "Malformed Options"
    parent: "orphan-group"
    position: 10

  # Connection with empty IP
  conn-empty-ip:
    _is_group: 0
    _protected: 0
    name: "Empty IP"
    description: "Connection with empty IP"
    parent: "orphan-group"
    method: "SSH"
    ip: ""
    port: 22
    user: "testuser"
    auth type: "password"
    pass: "testpass"
    method: SSH
    _is_group: 0
    _protected: 0
    name: "Empty IP"
    parent: "orphan-group"
    position: 11

  # Connection with non-numeric port
  conn-non-numeric-port:
    _is_group: 0
    _protected: 0
    name: "Non-numeric Port"
    description: "Connection with non-numeric port"
    parent: "orphan-group"
    method: "SSH"
    ip: "nonnumeric.example.com"
    port: "not-a-number"
    user: "testuser"
    auth type: "password"
    pass: "testpass"
    method: SSH
    _is_group: 0
    _protected: 0
    name: "Non-numeric Port"
    parent: "orphan-group"
    position: 12

  # Connection with empty name (should be handled)
  conn-empty-name:
    _is_group: 0
    _protected: 0
    name: ""
    description: "Connection with empty name"
    parent: "orphan-group"
    method: "SSH"
    ip: "empty-name.example.com"
    port: 22
    user: "testuser"
    auth type: "password"
    pass: "testpass"
    method: SSH
    _is_group: 0
    _protected: 0
    name: ""
    parent: "orphan-group"
    position: 13

  # Deeply nested group
  deep-group-1:
    _is_group: 1
    _protected: 0
    name: "Deep Group 1"
    description: "First level of deep nesting"
    parent: "orphan-group"
    expanded: 1
    position: 0

  deep-group-2:
    _is_group: 1
    _protected: 0
    name: "Deep Group 2"
    description: "Second level of deep nesting"
    parent: "deep-group-1"
    expanded: 1
    position: 0

  deep-group-3:
    _is_group: 1
    _protected: 0
    name: "Deep Group 3"
    description: "Third level of deep nesting"
    parent: "deep-group-2"
    expanded: 1
    position: 0

  deep-conn:
    _is_group: 0
    _protected: 0
    name: "Deep Connection"
    description: "Connection in deeply nested group"
    parent: "deep-group-3"
    method: "SSH"
    ip: "deep.example.com"
    port: 22
    user: "deepuser"
    auth type: "password"
    pass: "deeppass"
    method: SSH
    _is_group: 0
    _protected: 0
    name: "Deep Connection"
    parent: "deep-group-3"
    position: 1

  # Circular parent reference (group referencing itself)
  circular-group:
    _is_group: 1
    _protected: 0
    name: "Circular Group"
    description: "Group that references itself as parent"
    parent: "circular-group"
    expanded: 1
    position: 0

  # Connection with very long description
  conn-long-description:
    _is_group: 0
    _protected: 0
    name: "Long Description"
    description: |
      This is a very long description that spans multiple lines and contains
      a lot of text that might cause issues with display or storage.
      It includes various special characters: !@#$%^&*()_+-=[]{}|;':",./<>?
      And unicode: 你好世界 🌍 こんにちは 🗾 안녕하세요 🇰🇷
      And some more text to make it really long so we can test
      how the importer handles very long descriptions that might
      cause issues with display or storage in the UI or database.
    parent: "orphan-group"
    method: "SSH"
    ip: "longdesc.example.com"
    port: 22
    user: "testuser"
    auth type: "password"
    pass: "testpass"
    method: SSH
    _is_group: 0
    _protected: 0
    name: "Long Description"
    parent: "orphan-group"
    position: 14

clusters:
  "Auto Cluster":
    members: ["conn-duplicate-1"]
    scripts: []
  "Test Cluster":
    members: ["conn-missing-parent", "conn-unknown-type"]
    scripts:
      - name: "Test Script"
        command: "systemctl restart nginx"
        send on open: 0

macros:
  - txt: "echo hello\n"
    keybind: "Ctrl+H"
  - txt: "cd /var/log\n"
    keybind: ""
EOF

# -----------------------------------------------------------------------------
# expected-v5.yml: Expected v5 output after importing asbru-min.yml
# -----------------------------------------------------------------------------
cat > tests/fixtures/expected-v5.yml << 'EOF'
# Expected v5 output after importing asbru-min.yml
# This is the golden fixture for comparison

version: 5
meta:
  app: "pac-manager"
  created: "2026-12-15T00:00:00Z"
  modified: "2026-12-15T00:00:00Z"
  generator: "pac-manager-import"
settings:
  terminal:
    font: "Monospace 10"
    scrollback: 10000
    cursor_shape: "block"
    cursor_blink: true
    bell: "visual"
    theme: "System"
    palette: null
    copy_on_select: false
    middle_click_paste: true
    word_chars: "-A-Za-z0-9,./?%&#:_"
  behavior:
    close_tab_on_exit: true
    confirm_close_multiple_tabs: true
    restore_last_session: false
    single_click_open: false
    double_click_action: "connect"
    show_hidden_files: false
    auto_save_interval_seconds: 30
    allow_local_commands: true
    when_no_tabs: "placeholder"
    connect_timeout: 40
    max_sessions: 200
  local_shell:
    binary: "/bin/bash"
    options: ["-login"]
    directory: null
  logging:
    enabled: false
    directory: null
    filename_pattern: "%n_%Y%m%d_%H%M%S.log"
    timestamp_lines: false
    rotate_size_mb: 0
  secrets:
    backend: "auto"
    keepass:
      database: null
      keyfile: null
      entry_group: "PAC Manager"
    migration:
      legacy_blowfish_done: false
  ui:
    language: null
    theme: "System"
    groups_first: true
    show_recent: true
    recent: []
    keybindings: {}
    window:
      width: 1100
      height: 720
      sidebar_width: 280
      sidebar_visible: true
      x: -1
      y: -1
  cluster:
    default_broadcast: false
    show_badge_on_tabs: true
global_variables: []
macros: []
clusters: []
connections:
  - id: "a2686a5c8e784f15a712aa468de727f0"
    kind: "group"
    name: "Root"
    parent: null
    position: 0
    description: "Root group"
    icon: null
    color: null
    variables: []
    expanded: true
    defaults:
      user: null
      port: null
      terminal: null
  - id: "720f9d09cf0b449d82cbb8e98c0c9edc"
    kind: "connection"
    name: "SSH Connection"
    parent: "a2686a5c8e784f15a712aa468de727f0"
    position: 1
    description: "Test SSH connection"
    icon: null
    color: null
    variables: []
    type: "ssh"
    host: "example.com"
    port: 22
    user: "testuser"
    auth:
      method: "password"
      key_file: null
      key_passphrase_secret: false
      password_secret: true
      keepass_entry: null
      keepass_query: null
    terminal:
      inherit: true
      font: null
      theme: null
      scrollback: null
    expect:
      enabled: false
      rules: []
    commands:
      pre: []
      post: []
      local_shell_login: true
    proxy:
      type: "none"
      jump: null
      command: null
    logging:
      enabled: false
      pattern: null
      directory: null
      header: false
    wol:
      enabled: false
      mac: null
      broadcast: "255.255.255.255"
      port: 9
      wait_seconds: 0.0
      failure_policy: "warn"
    rdp:
      domain: null
      resolution: "1920x1080"
      fullscreen: true
      colors: "32"
      keyboard_layout: null
      password_in_argv: false
      gateway_host: null
      gateway_user: null
      gateway_domain: null
      drive_redirection: false
      ignore_certificate: null
    vnc:
      view_only: false
      fullscreen: true
      quality: 6
      password_in_argv: false
      encoding: null
      compress_level: 6
      shared: true
    cluster_ids: []
    options:
      extra_args: []
      env: {}
      open_in: "tab"
      ask_before_close: false
      allow_local_commands: true
      preflight_ping: false
      reconnect:
        enabled: false
        max_attempts: 3
        backoff_ms: 2000
        only_on_exit_codes: []
EOF

echo "All fixtures generated successfully!"
echo "Files created:"
echo "  tests/fixtures/asbru-min.yml"
echo "  tests/fixtures/asbru-blowfish.yml"
echo "  tests/fixtures/asbru-weird.yml"
echo "  tests/fixtures/expected-v5.yml"