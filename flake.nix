{
  description = "20 Useless Apps, an iPhone game, on a PC with keyboard, mouse or gamepad";

  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-26.11";

  outputs = { self, nixpkgs }:
    let
      system = "x86_64-linux";
      pkgs = nixpkgs.legacyPackages.${system};
    in
    {
      packages.${system} = rec {
        twenty-useless-apps = pkgs.callPackage ./package.nix { };
        default = twenty-useless-apps;
      };

      overlays.default = final: _prev: {
        twenty-useless-apps = final.callPackage ./package.nix { };
      };

      # programs.twenty-useless-apps.enable = true;
      nixosModules.default = import ./nix/module.nix [ "environment" "systemPackages" ];
      homeManagerModules.default = import ./nix/module.nix [ "home" "packages" ];

      checks.${system} = {
        build = self.packages.${system}.default;
        shellcheck = pkgs.runCommand "shellcheck" { } ''
          ${pkgs.shellcheck}/bin/shellcheck ${./twenty-useless-apps} ${./make-zip} ${./android/build.sh}
          touch $out
        '';
      };
    };
}
