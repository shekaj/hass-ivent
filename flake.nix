{
  description = "Development shell for hass-ivent";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixpkgs-unstable";
  };

  outputs =
    { self, nixpkgs }:
    let
      systems = [
        "aarch64-darwin"
        "x86_64-darwin"
        "aarch64-linux"
        "x86_64-linux"
      ];
      forAllSystems = f: nixpkgs.lib.genAttrs systems (system: f nixpkgs.legacyPackages.${system});

      # Runs hack/check in the caller's working tree (not a hermetic build).
      mkCheck =
        pkgs:
        pkgs.writeShellApplication {
          name = "check";
          runtimeInputs = [
            pkgs.python314
            pkgs.uv
          ];
          text = ''
            export UV_PYTHON_DOWNLOADS=never
            export UV_PYTHON_PREFERENCE=only-system

            # nix run keeps the caller's cwd; walk up to the repo root.
            while [[ ! -f hack/check && "$PWD" != / ]]; do
              cd ..
            done
            if [[ ! -f hack/check ]]; then
              echo "error: run from within the hass-ivent repository" >&2
              exit 1
            fi

            exec bash hack/check "$@"
          '';
        };
    in
    {
      apps = forAllSystems (pkgs: {
        check = {
          type = "app";
          program = "${mkCheck pkgs}/bin/check";
        };
      });

      devShells = forAllSystems (pkgs: {
        default = pkgs.mkShell {
          packages = [
            pkgs.python314
            pkgs.uv
            (mkCheck pkgs)
          ];

          env = {
            UV_PYTHON_DOWNLOADS = "never";
            UV_PYTHON_PREFERENCE = "only-system";
          };
        };
      });
    };
}
