include $(TOPDIR)/rules.mk

PKG_NAME:=luci-app-tr3600-mesh
PKG_VERSION:=1.0.0
PKG_RELEASE:=1
PKG_LICENSE:=MIT
include $(INCLUDE_DIR)/package.mk

define Package/luci-app-tr3600-mesh
  SECTION:=luci
  CATEGORY:=LuCI
  SUBMENU:=3. Applications
  TITLE:=Mesh of Cudy TR3600 and TR3000 routers
  DEPENDS:=+luci-base +rpcd +iw +ustp +usteer +dropbear +ucode +ucode-mod-nl80211
  PKGARCH:=all
endef

define Package/luci-app-tr3600-mesh/conffiles
/etc/config/tr3600_mesh
endef

define Build/Compile
endef

define Package/luci-app-tr3600-mesh/install
	$(CP) ./files/* $(1)/
	$(LN) /etc/config/tr3600_mesh $(1)/usr/lib/tr3600-mesh/saved
	find $(1) -type f \( -path '*/usr/libexec/*' -o -path '*/etc/init.d/*' -o -path '*/etc/uci-defaults/*' \) -exec chmod 0755 {} +
	chmod 0600 $(1)/etc/config/tr3600_mesh
endef

$(eval $(call BuildPackage,luci-app-tr3600-mesh))
